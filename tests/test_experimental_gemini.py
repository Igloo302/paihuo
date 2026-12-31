"""experimental/gemini: the plugin through a real paihuo, and its page modules."""

import base64
import json
import os
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests.experimental import ExperimentalCase, PageTests, load_page
from tests.harness import free_port, http_json
from tests.stub_cdp import GEMINI_START, FakeSocket, PageError, StubDevTools

OF_THE_USER = GEMINI_START + "/of-the-user"
PICTURE = b"\x89PNG\r\n\x1a\n" + b"\0" * 32  # More is not looked at.
GOOGLE = "https://lh3.googleusercontent.com/"
EXPIRED = 410, {"error": "acp session expired"}


class GeminiCase(ExperimentalCase):
    name = "gemini"
    done = "waiting_for_input"
    first = 2

    def send(self, sid, text="go on"):
        reply = self.post("/send", sid, text=text)
        self.assertEqual(reply[0], 200, reply)

    def folder(self, sid):
        return self.mod.files_folder(sid)

    def conversation(self, sid):
        """What the plugin remembers of a session."""
        with open(os.path.join(self.folder(sid), "conversation.json"), encoding="utf-8") as fh:
            return json.load(fh)

    def tabs(self):
        """The tabs that got a prompt, one after the other."""
        return [where for kind, where, _text in self.stub.log if kind == "SEND"]


class SharedTest(PageTests, GeminiCase):
    pass


class TurnTest(GeminiCase):
    def test_what_the_target_does_not_use(self):
        status, payload = self.try_start(self.target, folder=self.dir)
        self.assertEqual((status, payload["ignored"]), (200, ["folder"]))
        self.assertEqual(self.ends(payload["sid"])[0], self.done)

    def test_a_picture_is_asked_for_without_the_result_line(self):
        """Gemini would take the line for a part of the picture."""
        suffix = load_page("gemini").REPORT_SUFFIX
        self.assertEqual(suffix, self.mod.REPORT_SUFFIX)
        for text, kept in (("请画一只猫的图片", False), ("What is 12 times 12?", True)):
            sid = self.start(self.target, text=text, report=True)
            self.assertEqual(self.ends(sid)[0], self.done)
            sent = self.stub.happened("SEND")[-1][1]
            self.assertEqual(sent, text + ("\n\n" + suffix) * kept)
            self.post("/archive", sid)

    def test_an_error_of_the_page_is_tried_once_more(self):
        """In a new conversation from the start, else in the same one."""
        error, answers = "Something went wrong. Please try again later.", []
        stub = self.new_stub()
        stub.next_answer = lambda: answers.pop(0)
        answers += [error, "RESULT: ok"]
        sid = self.start(self.target)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok"))
        self.assertEqual([kind for kind, _text in stub.happened("OPEN", "CLOSE")], ["OPEN", "CLOSE", "OPEN"])
        answers += [error, "RESULT: ok again"]
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok again"))
        self.assertEqual(len(set(self.tabs()[1:])), 1)
        answers += [error, error]
        self.send(sid)
        activity, result, _text = self.ends(sid)
        self.assertEqual(activity, "failed")
        self.assertIn("Gemini shows an error instead of an answer: Something", result)
        self.assertEqual(len(self.tabs()), 6)
        answers += ["RESULT: FAIL the app says: something went wrong"]
        self.send(sid)
        self.assertEqual(self.ends(sid)[0], self.done)
        self.assertEqual(len(self.tabs()), 7)

    def test_a_refusal_is_the_answer(self):
        """So is a limit of the account. It is not sent again."""
        for words in (
            "身为一个语言模型，我没办法提供这方面的帮助。",
            "I'm a language model and can't help with that.",
            "抱歉，我无法完成你的请求。",
            "You have reached your limit. Please try again later.",
        ):
            stub = self.new_stub(reply=words)
            sid = self.start(self.target)
            self.assertEqual(self.ends(sid), (self.done, "", words))
            self.assertFalse(self.result(sid)["found"])
            self.assertEqual(len(stub.happened("SEND")), 1)
            self.post("/archive", sid)

    def test_the_address_of_gemini_may_be_the_bare_host(self):
        host = "https://gemini.google.com"
        with mock.patch.dict(os.environ, GEMINI_WEB_URL=host):
            sid = self.start(self.target)
            self.assertEqual(self.ends(sid)[:2], (self.done, "ok 2"))
            self.send(sid)
            self.assertEqual(self.ends(sid)[:2], (self.done, "ok 3"))
        self.assertEqual(self.stub.happened("OPEN"), [("OPEN", host)])

    def test_another_way_to_the_browser(self):
        """GEMINI_CDP_WS_URL, for a browser that has no /json."""
        self.use_port(1)
        self.stub.http = False
        with mock.patch.dict(os.environ, GEMINI_CDP_WS_URL=self.stub.ws()):
            self.assertEqual(self.ends(self.start(self.target))[:2], (self.done, "ok 2"))

    def test_nothing_is_sent_after_a_stop_while_the_page_loads(self):
        stubs = []
        for route in ("/stop", "/archive"):
            stub = self.new_stub(load_sec=3)
            stubs.append(stub)
            sid = self.start(self.target)
            self.until(lambda: "tab1" in stub.pages, 15)
            began = time.monotonic()
            self.assertEqual(self.post(route, sid)[0], 200)
            self.assertEqual(self.ends(sid), ("done", "FAIL stopped", ""))
            self.assertLess(time.monotonic() - began, 2.5)
        time.sleep(3.6)
        for stub in stubs:
            self.assertEqual(stub.happened("SEND", "TYPE"), [])

    def test_a_stop_while_chrome_does_not_answer(self):
        """It takes the connection and is silent."""
        stub = self.new_stub(frozen=True)
        sid = self.start(self.target)
        self.until(lambda: stub.happened("HANGS"), 15)
        began = time.monotonic()
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.ends(sid), ("done", "FAIL stopped", ""))
        self.assertLess(time.monotonic() - began, 2.5)
        stub.frozen = False
        time.sleep(1)
        self.assertEqual(stub.happened("SEND", "TYPE"), [])

    def test_a_lost_prompt_fails_soon(self):
        self.copy(SEND_CHECK_SEC=0.5)
        for fault, reason in (
            ("sends", "the prompt was not sent: it is still in the editor"),
            ("types", "the prompt could not be typed into the editor"),
        ):
            stub = self.new_stub(**{fault: False})
            result = "FAIL acp error -32000: " + reason
            self.assertEqual(self.ends(self.start(self.target)), ("failed", result, ""))
            self.assertEqual(stub.happened("SEND"), [])

    def test_unsent_prompt_rolls_back_and_closes_tab(self):
        self.copy(SEND_CHECK_SEC=0.5)
        stub = self.new_stub(sends=False)
        sid = self.start(self.target)
        activity, result, _text = self.ends(sid)
        self.assertEqual(activity, "failed")
        self.assertIn("the prompt was not sent: it is still in the editor", result)
        self.assertEqual(self.conversation(sid), {})
        self.assertEqual(len(stub.happened("CLOSE")), 1)
        self.assertEqual(stub.happened("BROWSER_CLOSE"), [])
        stub.sends = True
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 3"))
        self.assertEqual(self.tabs(), ["tab2"])
        self.assertEqual(self.conversation(sid)["empty"], False)
        self.assertIn("/chat-", self.conversation(sid)["url"])

    def test_unsent_prompt_single_tab_clears_hidden_draft(self):
        stub = self.new_stub(sends=False)
        for name in ("grok", "doubao"):
            del stub.pages[name]
        page = load_page("gemini")
        page.CDP_PORT = stub.port
        page.SEND_CHECK_SEC = 0.5
        page.READY_SETTLE_SEC = 0.0
        page.PASTE_SETTLE_SEC = 0.0
        page.POLL_SEC = 0.05
        reverted = []
        with self.assertRaises(page._PromptNotSent):
            page.run_turn(
                "hello draft",
                on_started=lambda _info: None,
                on_unsent=lambda: reverted.append(True),
                port=stub.port,
            )
        self.assertEqual(reverted, [True])
        self.assertEqual(stub.happened("CLOSE", "BROWSER_CLOSE"), [])
        self.assertEqual(len(stub.pages), 1)
        [tab] = list(stub.pages.values())
        self.assertEqual(tab.draft, "")
        self.assertIn(("DELETE", tab.id, "hello draft"), stub.log)

    def test_unsent_prompt_preserves_previous_empty_state(self):
        stub = self.new_stub(sends=False)
        chat_url = GEMINI_START + "/chat-empty"
        page = load_page("gemini")
        page.CDP_PORT = stub.port
        page.SEND_CHECK_SEC = 0.5
        page.READY_SETTLE_SEC = 0.0
        page.PASTE_SETTLE_SEC = 0.0
        page.POLL_SEC = 0.05
        state = {"target_id": "gone", "url": chat_url, "opened": True, "empty": True}
        before = dict(state)
        with self.assertRaises(page._PromptNotSent):
            page.run_turn(
                "retry prompt",
                target_id=state["target_id"],
                tab_url=state["url"],
                opened=state["opened"],
                empty=state["empty"],
                on_started=lambda info: state.update(info),
                on_unsent=lambda: (state.clear(), state.update(before)),
                port=stub.port,
            )
        self.assertEqual(state, before)
        self.assertEqual(len(stub.happened("CLOSE")), 1)


class ConversationTest(GeminiCase):
    """/send, after something has happened to the plugin, to paihuo or to the tab."""

    def talked(self, **settings):
        """(stub, sid, tab) after a first turn."""
        stub = self.new_stub(reply="RESULT: tests pass", **settings)
        sid = self.start(self.target)
        self.assertEqual(self.ends(sid)[1], "tests pass")
        stub.reply = "Sorry, I cannot do that."
        return stub, sid, stub.pages["tab1"]

    def end_process(self, sid):
        """As after 15 minutes without a message."""
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.mod.ACP_LIVE, {})

    def test_it_goes_on_in_the_same_tab_and_after_the_plugin_in_a_new_one(self):
        sid = self.start(self.target)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 2"))
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 3"))
        url = self.stub.pages["tab1"].url
        self.end_process(sid)
        self.assertNotIn("tab1", self.stub.pages)
        self.send(sid, "and again")
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 5"))
        self.assertEqual(self.tabs(), ["tab1", "tab1", "tab4"])
        self.assertEqual(self.stub.happened("OPEN"), [("OPEN", GEMINI_START), ("OPEN", url)])
        known = {"target_id": "tab4", "url": url, "opened": True, "empty": False}
        self.assertEqual(self.conversation(sid), known)

    def test_two_conversations_take_turns(self):
        """One plugin at a time: an idle one makes room, and comes back later."""
        sids = [self.start(self.target)]
        self.ends(sids[0])
        sids.append(self.start(self.target))
        self.ends(sids[1])
        for sid in sids * 2:
            self.send(sid)
            self.assertEqual(self.ends(sid)[0], self.done)
            self.assertEqual(list(self.mod.ACP_LIVE), [sid])
        chats = [len(chat) for chat in self.stub.chats.values() if chat]
        self.assertEqual(chats, [3, 3])
        gemini = [page for page in self.stub.pages if page.startswith("tab")]
        self.assertEqual(gemini, self.tabs()[-1:])
        self.stub.answer_sec = None
        self.send(sids[0])
        busy = 429, {"error": "gemini concurrency limit"}
        self.assertEqual(self.post("/send", sids[1], text="x"), busy)

    def test_without_its_notes_the_session_is_over(self):
        sid = self.start(self.target)
        self.ends(sid)
        for prepare in (
            lambda path: open(path, "w").close(),
            os.unlink,
            lambda path: shutil.rmtree(os.path.dirname(path)),
        ):
            self.end_process(sid)
            prepare(os.path.join(self.folder(sid), "conversation.json"))
            self.assertEqual(self.post("/send", sid, text="x"), EXPIRED)
        self.assertEqual(len(self.tabs()), 1)

    def test_an_archived_session_takes_no_message(self):
        sid = self.start(self.target)
        self.ends(sid)
        self.assertEqual(self.post("/archive", sid)[0], 200)
        self.assertEqual(self.post("/send", sid, text="x")[0], 410)
        self.assertNotEqual(self.show(sid)["markdown"], "")

    def test_an_earlier_answer_is_not_taken_for_the_new_one(self):
        self.copy(HISTORY_SETTLE_SEC=2)
        stub, sid, tab = self.talked(history_sec=0.5, history_polls=2)
        earlier = stub.chats[tab.url] = ["one", "two", "RESULT: tests pass"]
        del stub.pages["tab1"]
        self.send(sid, "now deploy it")
        self.assertEqual(self.ends(sid), (self.done, "", stub.reply))
        opened = [("OPEN", GEMINI_START), ("OPEN", tab.url)]
        self.assertEqual(stub.happened("OPEN"), opened)
        self.assertEqual(stub.chats[tab.url], earlier)
        self.assertEqual(earlier[3:], [stub.reply])

    def test_nothing_is_sent_into_a_conversation_that_does_not_load(self):
        self.copy(LOAD_TIMEOUT_SEC=2)
        stub, sid, _tab = self.talked()
        del stub.pages["tab1"]
        stub.history_sec = 60
        self.send(sid)
        activity, result, _text = self.ends(sid)
        self.assertEqual(activity, "failed")
        self.assertIn("earlier messages", result)
        self.assertEqual(len(stub.happened("SEND")), 1)

    def stopped_at_once(self, faults=0, **settings):
        """(stub, sid) after a first turn that has ended before its first word."""
        stub = self.new_stub(answer_sec=None, half=None, **settings)
        sid = self.start(self.target)
        self.until(lambda: self.conversation(sid).get("url"), 15)
        if faults:
            stub.faults = [PageError("the page is broken")] * faults
            self.assertIn("the page is broken", self.ends(sid)[1])
        self.end_process(sid)
        self.assertEqual(self.ends(sid)[2], "")
        return stub, sid

    def test_a_message_after_a_first_turn_that_has_left_no_answer(self):
        """No earlier answer is waited for, also if the tab was closed since."""
        self.copy(LOAD_TIMEOUT_SEC=2)
        for faults in (0, 5):
            stub, sid = self.stopped_at_once(faults)
            self.assertNotIn("tab1", stub.pages)
            self.send(sid)  # And once more the same.
            self.until_sent(2)
            self.end_process(sid)
            stub.answer_sec, stub.half = 0, "half of it"
            for _ in range(2):
                self.send(sid)
                self.assertEqual(self.ends(sid)[0], self.done)
                self.assertFalse(self.conversation(sid)["empty"])
            self.assertEqual([len(chat) for chat in stub.chats.values() if chat], [2])
            self.end_process(sid)

    def test_a_message_after_a_stop_in_the_tab_that_stayed(self):
        self.copy(LOAD_TIMEOUT_SEC=2)
        stub = self.new_stub(answer_sec=None, half=None)
        sid = self.start(self.target)
        self.until_sent()
        stub.pages["tab1"].front = True
        self.end_process(sid)
        stub.answer_sec = 0
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 3"))
        self.assertEqual(stub.happened("OPEN"), [("OPEN", GEMINI_START)])

    def test_an_answer_that_a_stop_has_left_is_waited_for(self):
        """Also if there was none until then. Else it would pass for the next one."""
        self.copy(LOAD_TIMEOUT_SEC=2, POLL_SEC=5)
        stub = self.new_stub(answer_sec=None, half=None)
        sid = self.start(self.target)
        self.until(lambda: self.conversation(sid).get("url"), 15)
        stub.half = "the first words"  # Before it is looked at again.
        self.end_process(sid)
        stub.answer_sec, stub.history_sec = 0, 60
        self.send(sid)
        self.assertIn("earlier messages", self.ends(sid)[1])
        self.assertEqual(len(stub.happened("SEND")), 1)

    def test_a_note_that_cannot_be_written_does_not_cost_the_answer(self):
        stub = self.new_stub(answer_sec=None)
        sid = self.start(self.target)
        self.until_sent()
        folder = self.folder(sid)
        self.addCleanup(lambda: os.path.exists(folder) and os.chmod(folder, 0o700))
        os.chmod(folder, 0o500)
        time.sleep(0.5)
        stub.answer_sec = 0
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 2"))
        with open(self.mod.acp_stderr_path(sid), encoding="utf-8") as fh:
            self.assertIn("conversation.json", fh.read())
        os.chmod(folder, 0o700)
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 3"))
        self.assertEqual(self.tabs(), ["tab1", "tab1"])

    def test_nothing_is_sent_if_the_tab_cannot_be_noted(self):
        """The next message would not find the conversation."""
        stub = self.new_stub(load_sec=1)
        sid = self.start(self.target)
        os.chmod(self.folder(sid), 0o500)
        self.addCleanup(os.chmod, self.folder(sid), 0o700)
        activity, result, _text = self.ends(sid)
        self.assertEqual(activity, "failed")
        self.assertIn("conversation.json", result)
        log = [kind for kind, _text in stub.happened("SEND", "CLOSE")]
        self.assertEqual(log, ["CLOSE"])

    def test_a_message_after_a_turn_that_found_no_browser(self):
        port = self.stub.port
        self.use_port(1)
        sid = self.start(self.target)
        self.assertIn("not reachable", self.ends(sid)[1])
        self.end_process(sid)
        self.use_port(port)
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 2"))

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
            self.end_process(sid)

    def test_a_tab_that_shows_something_else_during_the_answer(self):
        """That is not the result, and the next message does not go there."""
        self.copy(STOP_TRY_SEC=0.5)
        for turn, elsewhere in (
            (1, OF_THE_USER),
            (2, OF_THE_USER),
            (1, GEMINI_START),
            (1, "https://mail.example/new"),
        ):
            stub = self.new_stub(answer_sec=None)
            stub.chats[OF_THE_USER] = ["private one", "RESULT: private two"]
            sid = self.start(self.target)
            self.until(lambda: self.conversation(sid).get("url"), 15)
            tab = stub.pages["tab1"]
            address = tab.url
            if turn == 2:
                stub.answer_sec = 0
                self.assertEqual(self.ends(sid)[0], self.done)
                stub.answer_sec = None
                self.send(sid)
                self.until_sent(2)
            tab.visit(elsewhere)
            tab.draft = "Dear"
            activity, result, text = self.ends(sid)
            self.assertEqual((activity, text), ("failed", ""))
            self.assertIn("another site or conversation", result)
            self.assertFalse(self.conversation(sid)["empty"])  # Nobody has seen it.
            stub.answer_sec = 0
            self.send(sid)
            self.assertEqual(self.ends(sid)[0], self.done)
            self.assertEqual((tab.url, tab.draft), (elsewhere, "Dear"))
            self.assertEqual(stub.happened("OPEN")[1:], [("OPEN", address)])
            self.end_process(sid)

    def test_a_tab_that_shows_something_else_before_the_prompt(self):
        self.copy(HISTORY_SETTLE_SEC=2)
        stub, sid, tab = self.talked()
        stub.chats[OF_THE_USER] = ["private one"]
        stub.faults = [None, None]
        self.send(sid)
        self.until(lambda: not stub.faults, 15)  # It has polled twice.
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


class OptionsTest(GeminiCase):
    """model and effort, at the start and later."""

    def chosen(self, sid):
        """What the page of the last prompt is set to, after the turn."""
        self.assertEqual(self.ends(sid)[0], self.done)
        tab = self.stub.pages[self.tabs()[-1]]
        return tab.mode, tab.effort

    def test_what_targets_says(self):
        [row] = [row for row in self.rows("/targets")[1]["targets"] if row["id"] == self.target]
        page = load_page("gemini")
        for key, names in (("models", page._MODEL_ALIASES), ("efforts", page._EFFORT_ALIASES)):
            self.assertEqual([item["id"] for item in row[key]], list(names))
            self.assertTrue(all(item["label"] for item in row[key]))

    def test_they_hold_until_a_send_names_others(self):
        status, payload = self.try_start(self.target, model="helium", effort="medium")
        self.assertEqual((status, payload.get("ignored")), (200, None), payload)
        sid = payload["sid"]
        self.assertEqual(self.chosen(sid), ("Helium", "Medium"))
        self.stub.pages[self.tabs()[-1]].mode = "Neon"  # By hand.
        self.send(sid)
        self.assertEqual(self.chosen(sid), ("Helium", "Medium"))
        self.assertNotIn("ignored", self.post("/send", sid, text="x", effort="high")[1])
        self.assertEqual(self.chosen(sid), ("Helium", "High"))
        self.post("/stop", sid)  # The next turn is in another process and tab.
        self.send(sid)
        self.assertEqual(self.chosen(sid), ("Helium", "High"))
        self.post("/stop", sid)
        self.post("/send", sid, text="x", model="Deeper analysis", effort="low")
        self.assertEqual(self.chosen(sid), ("Neon", "Low"))

    def test_an_earlier_effort_waits_for_a_model_that_has_one(self):
        """Auto has none. Only a message that names both is wrong."""
        sid = self.start(self.target, effort="high")
        self.assertEqual(self.chosen(sid), ("Neon", "High"))
        self.post("/send", sid, text="x", model="auto")
        self.assertEqual(self.chosen(sid)[0], "Auto")
        self.send(sid)
        self.assertEqual(self.chosen(sid)[0], "Auto")
        self.post("/send", sid, text="x", model="auto", effort="low")
        activity, result, _text = self.ends(sid)
        self.assertEqual(activity, "failed")
        self.assertIn("'low') is not available for the current", result)
        self.post("/stop", sid)
        self.send(sid)  # In another process, which hears of both at the start.
        self.assertEqual(self.chosen(sid)[0], "Auto")
        self.post("/send", sid, text="x", model="neon")
        self.assertEqual(self.chosen(sid), ("Neon", "Low"))
        self.assertEqual(len(self.tabs()), 5)

    def test_a_model_that_the_page_does_not_offer(self):
        for body, words in (
            ({"model": "carbon"}, "locked or unavailable"),
            ({"model": "xenon"}, "available: Auto"),
            ({"model": "auto", "effort": "high"}, "is not available for the current"),
        ):
            stub = self.new_stub()
            sid = self.start(self.target, **body)
            activity, result, _text = self.ends(sid)
            self.assertEqual(activity, "failed")
            self.assertIn(words, result)
            self.assertEqual(stub.happened("SEND", "TYPE"), [])
            self.assertEqual(len(stub.happened("CLOSE")), 1)
            self.assertEqual(self.post("/send", sid, text="x", model="neon", effort="low")[0], 200)
            self.assertEqual(self.chosen(sid), ("Neon", "Low"))
            self.post("/archive", sid)


class TabTest(GeminiCase):
    """The tab of a conversation is closed with the process, if nobody uses it."""

    def test_a_tab_is_closed_at_the_end_of_the_session(self):
        for route in ("/stop", "/archive"):
            stub = self.new_stub()
            mine = stub.open_tab(OF_THE_USER)
            sid = self.start(self.target)
            self.assertEqual(self.ends(sid)[0], self.done)
            self.assertEqual(stub.happened("CLOSE"), [])
            self.assertEqual(self.post(route, sid)[0], 200)
            self.assertEqual([e[1] for e in stub.log if e[0] == "CLOSE"], self.tabs())
            self.assertIn(mine.id, stub.pages)

    def test_a_running_answer_is_stopped_before_its_tab_is_closed(self):
        """By /stop, or because paihuo is gone. The page shows its stop button late."""
        for end in (
            lambda sid, _proc: self.post("/stop", sid),
            lambda _sid, proc: proc.stdin.close(),
        ):
            stub = self.new_stub(answer_sec=None, busy_after_sec=0.8)
            sid = self.start(self.target)
            self.until(lambda: self.conversation(sid).get("url"), 15)
            proc = self.mod.ACP_LIVE[sid].proc
            end(sid, proc)
            proc.wait(10)
            log = [kind for kind, _text in stub.happened("STOP", "CLOSE")]
            self.assertEqual(log, ["STOP", "CLOSE"])

    def test_a_tab_that_somebody_uses_stays(self):
        def change(**fields):
            return lambda tab: [setattr(tab, *item) for item in fields.items()]

        for use in (
            change(front=True),
            change(draft="Dear"),
            change(url=OF_THE_USER),
            change(url="https://mail.example/new"),
            lambda tab: tab.begin(tab.id, "a question of the user"),
        ):
            stub = self.new_stub()
            sid = self.start(self.target)
            self.assertEqual(self.ends(sid)[0], self.done)
            stub.answer_sec = None
            use(stub.pages["tab1"])
            self.assertEqual(self.post("/archive", sid)[0], 200)
            self.assertIn("tab1", stub.pages)
            self.assertEqual(stub.happened("CLOSE", "BROWSER_CLOSE"), [])

    def test_the_last_tab_stays(self):
        stub = self.new_stub()
        sid = self.start(self.target)
        self.ends(sid)
        for name in ("grok", "doubao"):
            del stub.pages[name]
        self.post("/archive", sid)
        self.assertEqual(list(stub.pages), ["tab1"])

    def test_a_tab_of_the_user_with_the_same_conversation_stays(self):
        stub = self.new_stub()
        sid = self.start(self.target)
        self.ends(sid)
        url = stub.pages.pop("tab1").url
        mine = stub.open_tab(url)
        self.send(sid)
        self.assertEqual(self.ends(sid)[0], self.done)
        self.assertEqual(self.tabs()[-1], mine.id)
        self.assertIs(self.conversation(sid)["opened"], False)
        self.post("/archive", sid)
        self.assertIn(mine.id, stub.pages)

    def test_a_tab_of_a_turn_that_never_began_is_closed_at_once(self):
        """Also one for an old conversation. The next message opens another."""
        self.copy(LOAD_TIMEOUT_SEC=2)
        stub = self.new_stub(types=False)
        sid = self.start(self.target)
        self.assertEqual(self.ends(sid)[0], "failed")
        self.assertEqual(len(stub.happened("CLOSE")), 1)
        stub.types = True
        self.send(sid)
        self.assertEqual(self.ends(sid)[0], self.done)
        self.post("/stop", sid)
        stub.history_sec = 60
        self.send(sid)
        self.assertIn("earlier messages", self.ends(sid)[1])
        self.assertEqual(len(stub.happened("OPEN")), len(stub.happened("CLOSE")))
        stub.history_sec = 0
        self.send(sid)
        self.assertEqual(self.ends(sid)[0], self.done)
        self.assertEqual([len(chat) for chat in stub.chats.values() if chat], [2])

    def test_cleanup_closes_what_a_killed_plugin_has_left(self):
        sid = self.start(self.target)
        self.assertEqual(self.ends(sid)[0], self.done)
        proc = self.mod.ACP_LIVE[sid].proc
        os.kill(proc.pid, signal.SIGKILL)
        proc.wait(10)
        self.assertIn("tab1", self.stub.pages)
        command = [sys.executable, "-B", self.page_path, "cleanup"]
        for closed in (1, 0):
            out = subprocess.run(command, stdout=subprocess.PIPE, check=True).stdout
            self.assertEqual(json.loads(out), {"closed_tabs": closed, "closed_browser": False})
        self.assertNotIn("tab1", self.stub.pages)
        bad = subprocess.run(command + ["--all"], stderr=subprocess.PIPE)
        self.assertEqual(bad.returncode, 2)

    def test_cleanup_closes_nothing_while_a_session_is_open(self):
        """Its tab may look as if nobody needs it, and its Chrome is needed, too."""
        stub = self.new_stub(answer_sec=None, busy_after_sec=60)
        sid = self.start(self.target)
        self.until(lambda: self.conversation(sid).get("url"), 15)
        command = [sys.executable, "-B", self.page_path, "cleanup"]
        for more in ([], ["--close-browser"]):
            done = subprocess.run(command + more, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            self.assertEqual((done.returncode, done.stdout), (1, b""))
            self.assertIn(b"still open", done.stderr)
        self.assertEqual(stub.happened("CLOSE", "BROWSER_CLOSE"), [])
        stub.answer_sec = 0
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 2"))

    def test_cleanup_leaves_the_last_tab_of_several(self):
        """Without one, Chrome may quit. It closes a tab a moment after its answer."""
        stub = self.new_stub(close_sec=0.3)
        for number in (1, 2):
            tab = stub.open_tab(GEMINI_START + "/left-%d" % number)
            folder = os.path.join(self.dir, "logs", "files", "acp-left-%d" % number)
            os.makedirs(folder)
            with open(os.path.join(folder, "conversation.json"), "w") as fh:
                json.dump({"target_id": tab.id, "url": tab.url, "opened": True}, fh)
        for name in ("grok", "doubao"):
            del stub.pages[name]
        command = [sys.executable, "-B", self.page_path, "cleanup"]
        out = subprocess.run(command, stdout=subprocess.PIPE, check=True).stdout
        self.assertEqual(json.loads(out)["closed_tabs"], 1)
        self.assertEqual(len(stub.pages), 1)

    def test_left_over_and_leave_skip_malformed_notes(self):
        bracket_dir = os.path.join(self.dir, "dir[1]")
        files_dir = os.path.join(bracket_dir, "logs", "files")
        valid_note = {"target_id": "t1", "url": GEMINI_START + "/chat-1", "opened": True}
        cases = {
            "list": [],
            "no-id": {"url": GEMINI_START + "/chat-2", "opened": True},
            "bad-url": {"target_id": "t3", "url": 123, "opened": True},
            "valid": valid_note,
        }
        for name, data in cases.items():
            folder = os.path.join(files_dir, name)
            os.makedirs(folder)
            with open(os.path.join(folder, "conversation.json"), "w", encoding="utf-8") as fh:
                json.dump(data, fh)
        page = load_page("gemini")
        with mock.patch.object(page, "BASE_DIR", bracket_dir):
            self.assertEqual(list(page._left_over()), [valid_note])
        sys.path.insert(0, os.path.dirname(self.page_path))
        try:
            import plugin as gemini_plugin
        finally:
            del sys.path[0]
        closed_tabs = []
        closed_chrome = []
        with mock.patch.object(
            gemini_plugin.gemini_web, "close_tab", lambda tid, url: closed_tabs.append((tid, url))
        ), mock.patch.object(
            gemini_plugin.gemini_web, "close_chrome", lambda: closed_chrome.append(True)
        ):
            for name in ("list", "no-id", "bad-url"):
                gemini_plugin.leave({"files": os.path.join(files_dir, name)})
            gemini_plugin.leave({"files": os.path.join(files_dir, "missing")})
            gemini_plugin.leave({"files": os.path.join(files_dir, "valid")})
        self.assertEqual(closed_tabs, [("t1", valid_note["url"])])
        self.assertEqual(len(closed_chrome), 5)


class PictureTest(GeminiCase):
    """The pictures of an answer are files of the session."""

    def add(self, *names, **settings):
        """A stub whose answer has these pictures; returns their addresses."""
        urls = [GOOGLE + name for name in names]
        stub = self.new_stub(images=urls, **settings)
        stub.resources.update(dict.fromkeys(urls, PICTURE))
        return urls

    def hold(self, url):
        """This picture never comes. Returns an event that says when it is asked for."""
        real, asked, over = self.stub.do, threading.Event(), threading.Event()
        self.addCleanup(over.set)

        def do(where, method, params):
            if params.get("url") == url:
                asked.set()
                over.wait(20)
            return real(where, method, params)

        self.stub.do = do
        return asked

    def test_a_picture_is_in_the_text_the_files_and_the_result(self):
        [url] = self.add("one", reply="a bird\nRESULT: done")
        sid = self.start(self.target)
        self.assertEqual(self.ends(sid)[0], self.done)
        shown = self.show(sid)
        [path] = shown["files"]
        self.assertEqual(os.path.dirname(path), self.folder(sid))
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), PICTURE)
        result = "done | " + path
        text = "a bird\nRESULT: done\n\n![generated](%s)\nRESULT: %s" % (path, result)
        self.assertEqual(shown["markdown"], text)
        extracted = self.result(sid)
        self.assertEqual((extracted["result"], extracted["files"]), (result, [path]))

        self.stub.images, self.stub.reply = [], "just text\nRESULT: ok"
        self.send(sid, "describe it")
        self.assertEqual(self.ends(sid)[1], "ok")
        self.assertNotIn("files", self.show(sid))
        self.assertTrue(os.path.isfile(path))
        kept = ["conversation.json", os.path.basename(path)]
        self.assertEqual(sorted(os.listdir(self.folder(sid))), kept)

        self.mod.remove_logs(sid, self.mod.registry_session(sid))
        self.assertFalse(os.path.exists(self.folder(sid)))

    def test_without_a_result_line_the_paths_are_the_result(self):
        self.add("one", "two", reply="two birds")
        sid = self.start(self.target)
        self.ends(sid)
        extracted = self.result(sid)
        self.assertEqual(len(extracted["files"]), 2)
        self.assertEqual(extracted["result"], ", ".join(extracted["files"]))

    def test_twenty_pictures_are_the_most(self):
        """As many as paihuo takes. The address of the others stays in the text."""
        urls = self.add(*["p%02d" % n for n in range(22)])
        for number, url in enumerate(urls):  # Not all the same.
            self.stub.resources[url] = PICTURE + b"%d" % number
        sid = self.start(self.target)
        self.assertEqual(self.ends(sid)[0], self.done)
        files = self.result(sid)["files"]
        self.assertEqual(len(files), 20)
        self.assertEqual(self.show(sid)["files"], files)
        with open(self.mod.acp_log_path(sid), encoding="utf-8") as fh:
            text = fh.read()
        for url in urls:
            self.assertEqual(url in text, url in urls[20:], url)

    def test_a_picture_that_does_not_come_does_not_cost_the_answer(self):
        self.copy(IMAGES_SEC=2)
        urls = self.add("good", "bad", "late")
        self.stub.resources[urls[1]] = b"<html>sign in</html>"
        del self.stub.resources[urls[2]]
        self.hold(urls[2])
        sid = self.start(self.target)
        activity, result, text = self.ends(sid)
        self.assertEqual(activity, self.done)
        [path] = self.show(sid)["files"]
        self.assertEqual(result, "ok 2 | " + path)
        self.assertEqual(text.count("[image download failed: "), 2, text)
        for url in urls[1:]:
            self.assertIn("![generated](%s)" % url, text)

    def test_a_small_picture_comes_through_the_download_button(self):
        """From a Chrome of its own. In the everyday one a download of the user could
        come into the folder, which is removed again."""
        [url] = self.add("one", ui_download_bytes=PICTURE + b"full size")
        everyday = os.path.join(self.dir, "DevToolsActivePort")
        for own in (True, False):
            if not own:
                with open(everyday, "w") as fh:
                    fh.write("%d\n/devtools/browser/stub\n" % self.stub.port)
                self.copy(DEVTOOLS_ACTIVE_PORT_PATHS=(everyday,))
                self.use_port(1)
            sid = self.start(self.target)
            self.assertEqual(self.ends(sid)[0], self.done)
            [path] = self.show(sid)["files"]
            with open(path, "rb") as fh:
                self.assertEqual(fh.read(), PICTURE + b"full size" * own)
            kept = ["conversation.json", os.path.basename(path)]
            self.assertEqual(sorted(os.listdir(self.folder(sid))), kept)
            self.assertEqual(bool(self.stub.download_path), own)
            self.stub.download_path = ""
            self.post("/stop", sid)
        self.assertEqual(len(self.stub.happened("CLOSE")), 1)  # Not in the everyday one.

    def test_an_end_while_a_picture_comes_keeps_the_text(self):
        """But not its conclusion, as with every turn that did not end by itself."""
        self.enable(self.name, timeout=3)
        late = "FAIL acp turn hard timeout after 3s"
        for activity, result in (("done", "FAIL stopped"), ("failed", late)):
            [url] = self.add("late")
            asked = self.hold(url)
            sid = self.start(self.target)
            self.assertTrue(asked.wait(15))
            if activity == "done":
                self.assertEqual(self.post("/stop", sid)[0], 200)
            text = "answer 2\nRESULT: ok 2\n\n![generated](%s)\nRESULT: FAIL stopped" % url
            self.assertEqual(self.ends(sid), (activity, result, text))
            self.assertNotIn("files", self.show(sid))

    def test_the_data_of_a_picture_is_no_text(self):
        """A page may have the whole picture in its address."""
        data = "data:image/png;base64," + base64.b64encode(PICTURE).decode("ascii")
        self.new_stub(images=[data])
        sid = self.start(self.target)
        self.assertIn(self.show(self.finish(sid))["files"][0], self.show(sid)["markdown"])
        self.assertNotIn("data:", self.show(sid)["markdown"])
        self.post("/stop", sid)
        os.unlink(os.path.join(os.path.dirname(self.page_path), "gemini_web_images.py"))
        text = self.show(self.finish(self.start(self.target)))["markdown"]
        self.assertIn("[image]", text)
        self.assertNotIn("data:", text)

    def finish(self, sid):
        self.assertEqual(self.ends(sid)[0], self.done)
        return sid

    def test_without_the_module_for_pictures_there_are_addresses(self):
        [url] = self.add("one")
        path = os.path.join(os.path.dirname(self.page_path), "gemini_web_images.py")
        for prepare in (os.unlink, lambda path: self.write(path, "raise SystemExit(3)\n")):
            prepare(path)
            sid = self.finish(self.start(self.target))
            self.assertNotIn("files", self.show(sid))
            self.assertIn("![generated](%s)" % url, self.show(sid)["markdown"])
            self.post("/stop", sid)

    @staticmethod
    def write(path, text):
        with open(path, "w") as fh:
            fh.write(text)


class ChromeTest(GeminiCase):
    """Chrome is not open, or not as the plugin needs it."""

    def setUp(self):
        super().setUp()
        self.cdp_port = free_port()
        self.use_port(self.cdp_port)
        self.profile = os.path.join(self.dir, "chrome-profile")
        self.chrome = os.path.join(self.dir, "tools", "chrome")
        note = os.path.join(self.dir, "opened.txt")
        self.program(self.chrome, 'echo "$*" >> "%s"\nenv > "%s.env"\n' % (note, note))
        os.environ["GEMINI_CHROME_BIN"] = self.chrome

    def open_window(self):
        """What Chrome does once it is started: the program only makes a note."""
        self.until(self.opened, 15)
        window = StubDevTools(self.cdp_port)
        self.addCleanup(window.close)

    def test_a_closed_chrome_is_opened_for_a_task_and_only_then(self):
        """With the profile in the folder of paihuo, where the sign-in is."""
        os.mkdir(self.profile)  # `gemini_web.py launch` was used before.
        self.assertIn(self.target, self.ids())
        self.assertEqual(self.opened(), [])
        self.mod.TOKEN_ENV_NAMES.add("PAIHUO_TEST_TOKEN")
        app = threading.Thread(target=self.open_window)
        app.start()
        with mock.patch.dict(os.environ, PAIHUO_TEST_TOKEN="secret"):
            sid = self.start(self.target)
            self.assertEqual(self.ends(sid)[:2], (self.done, "ok 2"))
        app.join()
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 3"))
        [line] = self.opened()  # Only once: then it is open.
        self.assertIn("--user-data-dir=%s " % self.profile, line)
        self.assertIn("--remote-debugging-port=%d " % self.cdp_port, line)
        self.assertIn("--remote-debugging-address=127.0.0.1 ", line)
        with open(self.dir + "/opened.txt.env") as fh:
            self.assertNotIn("PAIHUO_TEST_TOKEN", fh.read())

    def with_chrome(self, by_hand=False, idle_close=0.5):
        """(window, sid) after a turn in a Chrome that a task or `launch` has opened."""
        self.copy(IDLE_CLOSE_BROWSER_SEC=idle_close)
        if os.path.exists(self.dir + "/opened.txt"):
            os.unlink(self.dir + "/opened.txt")
        os.makedirs(self.profile, exist_ok=True)
        windows = []

        def app():
            self.until(self.opened, 15)
            window = StubDevTools(self.cdp_port)
            window.close_sec = 0.3  # The tab of the plugin is no reason to stay open.
            window.open_tab(GEMINI_START)  # Chrome starts with this one.
            windows.append(window)

        opens = threading.Thread(target=app)
        opens.start()
        if by_hand:
            subprocess.run([sys.executable, "-B", self.page_path, "launch"], check=True, stdout=subprocess.DEVNULL)
        sid = self.start(self.target)
        self.stub = None
        self.assertEqual(self.ends(sid)[0], self.done)
        opens.join()
        return windows[0], sid

    def test_the_chrome_of_a_task_is_closed_when_nobody_needs_it(self):
        def visit(window):
            window.open_tab("https://mail.example/inbox")

        def again(_window):
            subprocess.run([sys.executable, "-B", self.page_path, "launch"], check=True, stdout=subprocess.DEVNULL)

        def start_page(window):
            [page] = [page for page in window.pages.values() if page.url == GEMINI_START]
            return page

        def write(window):
            start_page(window).draft = "a long text of the user"

        def ask(window):
            window.answer_sec = window.half = None
            start_page(window).begin("tab1", "a question of the user")

        def read(window):
            window.chats[GEMINI_START] = ["an answer for the user"]

        def silent(window):
            window.faults = [None, PageError("no answer")]  # The first is for our tab.

        def another(window):
            window.ws = lambda path="browser/later": "ws://127.0.0.1:%d/devtools/%s" % (window.port, path)

        for by_hand, idle, use, closed in (
            (False, 0.7, None, 1),
            (False, 0, None, 0),  # Another session may need it at once.
            (False, 0.7, visit, 0),
            (False, 0.7, write, 0),
            (False, 0.7, ask, 0),
            (False, 0.7, read, 0),
            (False, 0.7, silent, 0),
            (False, 0.7, again, 0),
            (False, 0.7, another, 0),  # Quit, and opened again with the same port.
            (True, 0.7, None, 0),
        ):
            window, sid = self.with_chrome(by_hand, idle_close=0.5 if idle else 60)
            try:
                if use:
                    use(window)
                time.sleep(idle)
                self.assertEqual(self.post("/stop", sid)[0], 200)
                seen = len(window.happened("BROWSER_CLOSE"))
                self.assertEqual(seen, closed, (by_hand, idle, use))
                self.assertEqual(len(window.happened("CLOSE")), 1)
                if not closed and use is not another:
                    command = [sys.executable, "-B", self.page_path, "cleanup", "--close-browser"]
                    out = subprocess.run(command, stdout=subprocess.PIPE, check=True).stdout
                    self.assertTrue(json.loads(out)["closed_browser"])
                    self.assertEqual(len(window.happened("BROWSER_CLOSE")), 1)
            finally:
                window.close()

    def test_cleanup_never_closes_another_chrome(self):
        """One that answers on the port, but was not opened with our profile here."""
        window = StubDevTools(self.cdp_port)
        self.addCleanup(window.close)
        os.mkdir(self.profile)
        command = [sys.executable, "-B", self.page_path, "cleanup", "--close-browser"]
        out = subprocess.run(command, stdout=subprocess.PIPE, check=True).stdout
        self.assertEqual(json.loads(out), {"closed_tabs": 0, "closed_browser": False})
        self.assertEqual(window.happened("BROWSER_CLOSE"), [])

    def test_cleanup_does_not_say_that_a_silent_chrome_is_closed(self):
        window = StubDevTools(self.cdp_port)
        self.addCleanup(window.close)
        window.frozen = True
        os.mkdir(self.profile)
        with open(os.path.join(self.profile, "paihuo-opened.json"), "w") as fh:
            json.dump({"browser": window.ws(), "by": "task"}, fh)
        command = [sys.executable, "-B", self.page_path, "cleanup", "--close-browser"]
        out = subprocess.run(command, stdout=subprocess.PIPE, check=True).stdout
        self.assertIs(json.loads(out)["closed_browser"], False)

    def test_a_bad_idle_time_is_a_502_with_the_name_of_the_variable(self):
        name = "GEMINI_IDLE_CLOSE_BROWSER_SEC"
        for value in ("soon", "-1", "1.5"):
            with mock.patch.dict(os.environ, {name: value}):
                self.assertIn(name, self.refused(), value)

    def chrome_of_a_task(self):
        """The arguments and the environment of the Chrome that a task opens."""
        app = threading.Thread(target=self.open_window)
        app.start()
        self.assertEqual(self.ends(self.start(self.target))[:2], (self.done, "ok 2"))
        app.join()
        [line] = self.opened()
        with open(self.dir + "/opened.txt.env") as fh:
            return line, dict(row.partition("=")[::2] for row in fh.read().splitlines())

    def test_another_profile(self):
        with mock.patch.dict(os.environ, GEMINI_CHROME_PROFILE=self.dir + "/mine"):
            os.mkdir(self.dir + "/mine")
            line, _env = self.chrome_of_a_task()
        self.assertIn("--user-data-dir=%s/mine " % self.dir, line)

    def test_a_profile_that_is_not_absolute_is_in_the_folder_of_paihuo(self):
        """Not in workspace/, where a plugin runs: `launch` does not know that."""
        with mock.patch.dict(os.environ, GEMINI_CHROME_PROFILE="mine"):
            os.mkdir(self.dir + "/mine")
            line, _env = self.chrome_of_a_task()
        self.assertIn("--user-data-dir=%s/mine " % self.dir, line)

    def test_what_chrome_has_to_know_of_the_proxy_and_the_desktop(self):
        """A plugin gets only the variables that its manifest names."""
        os.mkdir(self.profile)
        names = ["http_proxy", "https_proxy", "all_proxy", "no_proxy"]
        names += [name.upper() for name in names]
        names += ["XDG_CURRENT_DESKTOP", "DESKTOP_SESSION"]
        names += ["XDG_SESSION_TYPE", "KDE_SESSION_VERSION"]
        values = {name: "http://127.0.0.1:1/" + name for name in names}
        with mock.patch.dict(os.environ, values):
            _line, env = self.chrome_of_a_task()
        self.assertEqual({name: env.get(name) for name in names}, values)

    def test_chrome_is_opened_only_if_launch_was_used(self):
        """Nobody is signed in to a new profile, and there is the everyday Chrome."""
        activity, result, _text = self.ends(self.start(self.target))
        self.assertEqual((activity, self.opened()), ("failed", []))
        self.assertIn("python3 %s launch" % self.page_path, result)

    def test_the_everyday_chrome_with_its_port_file(self):
        """The user has allowed it at chrome://inspect/#remote-debugging."""
        stub = StubDevTools()
        self.addCleanup(stub.close)
        path = os.path.join(self.dir, "DevToolsActivePort")
        with open(path, "w") as fh:
            fh.write("%d\n/devtools/browser/stub\n" % stub.port)
        self.copy(DEVTOOLS_ACTIVE_PORT_PATHS=(path,))
        sid = self.start(self.target)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 2"))
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.send(sid)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 3"))
        self.assertEqual(len(stub.happened("OPEN")), 1)
        self.assertEqual(self.opened(), [])

    def test_a_stop_while_chrome_starts(self):
        os.mkdir(self.profile)
        sid = self.start(self.target)
        self.until(self.opened, 15)
        began = time.monotonic()
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.ends(sid)[:2], ("done", "FAIL stopped"))
        self.assertLess(time.monotonic() - began, 2.5)


class RestartTest(GeminiCase):
    """The real main() in a child process."""

    def boot(self):
        port = free_port()
        proc = subprocess.Popen(
            [sys.executable, "-B", os.path.join(self.dir, "paihuo.py")],
            cwd=self.dir,
            env=dict(os.environ, HOME=self.dir, PAIHUO_PORT=str(port)),
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)

        def up():
            try:
                return http_json(port, "GET", "/health")[0] == 200
            except OSError:
                return False

        self.until(up, 20)
        self.port = port
        return proc

    def test_a_conversation_goes_on_after_a_restart(self):
        proc = self.boot()
        sid = self.start(self.target)
        self.assertEqual(self.ends(sid)[:2], (self.done, "ok 2"))
        for sig in (signal.SIGTERM, signal.SIGKILL):
            proc.send_signal(sig)
            proc.wait(20)
            proc = self.boot()
            self.send(sid)
            self.assertEqual(self.ends(sid)[0], self.done)
        self.assertEqual([len(chat) for chat in self.stub.chats.values() if chat], [3])
        self.assertEqual(len([p for p in self.stub.pages if p.startswith("tab")]), 1)

    def test_a_restart_before_the_first_word_of_the_first_answer(self):
        self.copy(LOAD_TIMEOUT_SEC=2)
        self.stub.answer_sec, self.stub.half = None, None
        proc = self.boot()
        sid = self.start(self.target)
        self.until(lambda: self.conversation(sid).get("url"), 15)
        proc.send_signal(signal.SIGTERM)
        proc.wait(20)
        self.until(lambda: self.stub.happened("CLOSE"), 10)
        self.stub.answer_sec = 0
        self.boot()
        self.send(sid)
        self.assertEqual(self.ends(sid)[0], self.done)

    def test_a_turn_that_paihuo_does_not_see_to_its_end(self):
        self.httpd.shutdown()
        self.stub.answer_sec = None
        proc = self.boot()
        for number, sig, reason in (
            (1, signal.SIGKILL, "FAIL paihuo restarted"),
            (2, signal.SIGTERM, "FAIL paihuo stopped"),
        ):
            sid = self.start(self.target)
            self.until_sent(number)
            proc.send_signal(sig)
            proc.wait(20)
            self.until(lambda: len(self.stub.happened("STOP")) == number, 10)
            proc = self.boot()
            self.assertEqual(self.result(sid)["result"], reason)


class PageModuleTest(unittest.TestCase):
    """gemini_web.py alone."""

    HOME = "https://gemini.google.com/app"
    MINE = HOME + "/mine"

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.page = load_page("gemini")
        self.page.CDP_PORT = free_port()
        self.page.CHROME_BIN = sys.executable
        self.page.CHROME_PROFILE = os.path.join(self.dir, "chrome-profile")

    def test_the_general_name_of_a_chrome_port_is_not_read(self):
        with mock.patch.dict(os.environ, CHROME_CDP_PORT="127.0.0.1:9"):
            del os.environ["GEMINI_CDP_PORT"]
            self.assertEqual(load_page("gemini").CDP_PORT, 9222)

    def everyday_chrome(self, port):
        path = os.path.join(self.dir, "DevToolsActivePort")
        with open(path, "w") as fh:
            fh.write("%d\n/devtools/browser/stub\n" % port)
        self.page.DEVTOOLS_ACTIVE_PORT_PATHS = (path,)

    def new_stub(self, port=0):
        stub = StubDevTools(port)
        self.addCleanup(stub.close)
        return stub

    def launch(self):
        """What it returns, and how it has started Chrome."""
        started = []

        def popen(args, **options):
            started.append((args[1:], options))
            self.new_stub(self.page.CDP_PORT)

        with mock.patch.object(self.page.subprocess, "Popen", popen):
            return self.page.launch_profile_chrome(), started

    def test_launch_looks_only_at_its_own_port(self):
        for port in (free_port(), self.new_stub().port):
            self.everyday_chrome(port)
            self.page.CDP_PORT = free_port()
            launched, [(args, options)] = self.launch()
            expected = {"port": self.page.CDP_PORT, "launched": True, "mode": "http"}
            self.assertEqual(launched, expected)
            for arg in (
                "--remote-debugging-port=%d" % self.page.CDP_PORT,
                "--remote-debugging-address=127.0.0.1",
                "--user-data-dir=" + self.page.CHROME_PROFILE,
            ):
                self.assertIn(arg, args)
            # It outlives the plugin and shares no pipe with it.
            self.assertEqual(options["stdin"], self.page.subprocess.DEVNULL)
            self.assertIs(options["start_new_session"], True)
            self.assertNotIn("env", options)  # That of a plugin is filtered already.
            self.assertEqual(self.launch(), (dict(expected, launched=False), []))

    def test_on_a_mac_the_system_opens_it(self):
        """For a task in the background, so that the user can go on typing."""
        self.page.CHROME_BIN = os.path.join(self.dir, "Any.app/Contents/MacOS/Any")
        os.makedirs(self.page.CHROME_BIN)
        app = os.path.join(self.dir, "Any.app")
        for for_task, options in ((True, ["-g", "-na", app]), (False, ["-na", app])):
            self.page.CDP_PORT = free_port()
            started = []

            def popen(args, **_options):
                started.append(args)
                self.new_stub(self.page.CDP_PORT)

            with mock.patch.object(self.page.sys, "platform", "darwin"):
                with mock.patch.object(self.page.subprocess, "Popen", popen):
                    self.page.launch_profile_chrome(for_task=for_task)
            [args] = started
            self.assertEqual(args[: len(options) + 2], ["open"] + options + ["--args"])
            self.assertIn("--user-data-dir=" + self.page.CHROME_PROFILE, args)

    def test_launch_starts_no_chrome_if_its_port_is_taken(self):
        stub = self.new_stub()
        stub.http = False
        self.everyday_chrome(stub.port)
        self.page.CDP_PORT = stub.port
        with mock.patch.object(self.page.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(self.page.GeminiWebError, "GEMINI_CDP_PORT"):
                self.page.launch_profile_chrome(timeout=1)
        popen.assert_not_called()

    def test_a_chrome_that_never_opens_its_port(self):
        with mock.patch.object(self.page.subprocess, "Popen") as popen:
            with self.assertRaisesRegex(self.page.GeminiWebError, "never opened"):
                self.page.launch_profile_chrome(timeout=0.1)
        self.assertEqual(popen.call_count, 1)

    def test_a_port_file_counts_only_if_something_answers(self):
        self.everyday_chrome(free_port())
        self.assertFalse(self.page.cdp_status()["ok"])
        self.everyday_chrome(self.new_stub().port)
        self.assertEqual(self.page.cdp_status()["mode"], "active_port")

    def test_a_chrome_that_does_not_list_its_tabs_stays_open(self):
        """The user may have pages in it."""
        window = self.new_stub(self.page.CDP_PORT)
        os.mkdir(self.page.CHROME_PROFILE)
        self.page._note_who_opened(self.page.CDP_PORT, "task")
        self.page._LAST_TURN -= 3600
        with mock.patch.object(self.page, "list_targets", lambda port=None: None):
            self.assertFalse(self.page.close_chrome())
        self.assertEqual(window.happened("BROWSER_CLOSE"), [])
        self.assertTrue(self.page.close_chrome())
        self.assertEqual(len(window.happened("BROWSER_CLOSE")), 1)

    def test_it_accepts_no_terms_for_the_user(self):
        """Only a dialog that tells something is closed."""
        cdp = mock.Mock(stop_event=None)
        cdp.eval.return_value = None
        self.page._dismiss_popups(cdp)
        [labels] = re.findall(r"labelRe = /\^\((.*?)\)\$/i", cdp.eval.call_args[0][0])
        self.assertEqual(labels.split("|"), ["Acknowledge", "Got it", "知道了", "好的"])

    def test_helpers_and_ws_safety(self):
        gw = self.page
        self.assertEqual(gw.extract_result("RESULT: one\nRESULT: two"), "two")
        url = "https://example.com/a.png"
        text, images = gw._format_reply({"text": "hi", "images": [url]})
        self.assertIn("![generated](%s)" % url, text)
        self.assertEqual(images, [url])

        with mock.patch.dict(os.environ, GEMINI_CDP_WS_URL="ws://127.0.0.1:9222/x"):
            status = gw.cdp_status()
        self.assertEqual((status["mode"], status["ws_url"]), ("env_ws", "ws://127.0.0.1:9222/x"))

        ws = gw._WS.__new__(gw._WS)
        ws.sock = FakeSocket()
        ws._send_pong(b"y" * 200)
        self.assertEqual(ws.sock.sent[1] & 0x7F, 125)

        fake = FakeSocket()
        with mock.patch.object(gw.socket, "create_connection", return_value=fake):
            with self.assertRaises(gw.GeminiWebError):
                gw._WS("ws://127.0.0.1:9999/test")
        self.assertTrue(fake.closed)

        for bad_url in (
            "wss://127.0.0.1:9222/x",
            "http://127.0.0.1:9222/x",
            "ws://example.com:9222/x",
        ):
            with mock.patch.object(gw.socket, "create_connection") as dial:
                with self.assertRaises(gw.GeminiWebError):
                    gw._WS(bad_url)
                dial.assert_not_called()
            with mock.patch.dict(os.environ, GEMINI_CDP_WS_URL=bad_url):
                with self.assertRaises(gw.GeminiWebError):
                    gw.cdp_status()

    def connect(self, mode, tabs, **kwargs):
        """The id of the tab that was used, and the address that was opened."""
        opened = []

        def open_tab(url):
            opened.append(url)
            return "new"

        def send(_cdp, method, params=None, **_kwargs):
            if method == "Target.getTargets":
                rows = [{"type": "page", "targetId": k, "url": u} for k, u in tabs]
                return {"targetInfos": rows}
            if method == "Target.createTarget":
                return {"targetId": open_tab(params["url"])}
            return {"sessionId": "s"}

        socket_url = "ws://127.0.0.1:1/x"
        rows = [
            {"type": "page", "id": k, "url": u, "webSocketDebuggerUrl": socket_url}
            for k, u in tabs
        ]
        status = {"ok": True, "mode": mode, "port": 1, "ws_url": socket_url}
        with mock.patch.multiple(
            self.page,
            _WS=mock.Mock(),
            cdp_status=lambda port=None: status,
            list_targets=lambda port=None: rows,
            _create_tab_http=lambda port, url: {
                "id": open_tab(url),
                "webSocketDebuggerUrl": socket_url,
            },
        ), mock.patch.object(self.page.CDP, "send", send):
            return self.page.connect_tab(**kwargs)[1], opened

    def test_a_turn_never_uses_a_foreign_tab(self):
        foreign = [("a", self.HOME), ("b", self.HOME + "/other")]
        send = {"target_id": "old", "tab_url": self.MINE}
        for mode in ("http", "active_port"):
            for tabs, kwargs, expected in (
                (foreign + [("old", self.MINE)], send, ("old", [])),
                (foreign + [("c", self.MINE)], send, ("c", [])),
                (foreign, send, ("new", [self.MINE])),
                (foreign, dict(send, tab_url=self.HOME), ("new", [self.HOME])),
                (foreign, {}, ("new", [self.HOME])),
            ):
                with self.subTest(mode=mode, kwargs=kwargs):
                    self.assertEqual(self.connect(mode, tabs, **kwargs), expected)

    def test_a_tab_that_is_gone_without_an_address(self):
        for mode in ("http", "active_port"):
            with self.assertRaisesRegex(self.page.GeminiWebError, "tab .* is gone"):
                self.connect(mode, [("a", self.HOME)], target_id="old")


if __name__ == "__main__":
    unittest.main()
