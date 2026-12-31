"""Experimental grokbot:desktop, gemini:web and doubao:desktop bridges."""

import json
import os
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests.harness import ServerCase
from tests.test_sessions import KEYS as SESSION_KEYS


class FakeSocket(object):
    def __init__(self):
        self.sent = bytearray()
        self.closed = False

    def settimeout(self, _timeout):
        pass

    def sendall(self, data):
        self.sent.extend(data)

    def recv(self, _size):
        return b""

    def close(self):
        self.closed = True


class BridgeHttpTest(ServerCase):
    def setUp(self):
        super().setUp()
        self.mod.grokbot_desktop.APP_PATH = self.dir  # Something that exists.
        self.mod.doubao_desktop.APP_PATH = self.dir  # Something that exists.

    def listed_sessions(self):
        rows = self.rows("/sessions")[1]["sessions"]
        for row in rows:
            self.assertEqual(set(row), SESSION_KEYS)
        return {row["sid"]: row for row in rows}

    def mcp_tool(self, name, arguments):
        status, payload = self.call(
            "POST",
            "/mcp",
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            },
        )
        self.assertEqual(status, 200, payload)
        res = payload["result"]
        return res["isError"], json.loads(res["content"][0]["text"])

    def test_targets_health_and_unknown_subtargets(self):
        targets = [t["id"] for t in self.rows("/targets")[1]["targets"]]
        self.assertIn("grokbot:desktop", targets)
        self.assertIn("gemini:web", targets)
        self.assertIn("doubao:desktop", targets)
        status, health = self.call("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["targets"]["grokbot"], 1)
        self.assertEqual(health["targets"]["gemini"], 1)
        self.assertEqual(health["targets"]["doubao"], 1)
        for bad in ("grokbot:other", "gemini:other", "doubao:other"):
            status, payload = self.call("POST", "/start", {"target": bad, "text": "hi"})
            self.assertEqual(status, 400, (bad, payload))

    def test_grokbot_lifecycle_and_multiturn(self):
        calls = []

        def fake_run_turn(prompt, bot_query=None, timeout=None, settle=None, on_started=None, stop_event=None):
            calls.append((prompt, bot_query))
            if on_started:
                on_started({"bot": "Bot A", "bot_id": "bot-123"})
            return {
                "status": "done",
                "bot": "Bot A",
                "bot_id": "bot-123",
                "key": "k1",
                "text": "working\nRESULT: grok ok %d" % len(calls),
                "result": "grok ok %d" % len(calls),
            }

        self.mod.grokbot_desktop.run_turn = fake_run_turn
        status, payload = self.call(
            "POST",
            "/start",
            {
                "target": "grokbot:desktop",
                "text": "first",
                "model": "Bot A",
                "folder": "/tmp",
                "effort": "high",
            },
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["ignored"], ["folder", "effort"])
        sid = payload["sid"]
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "grok ok 1")
        self.assertIn("working", self.show(sid)["markdown"])

        row = self.listed_sessions()[sid]
        self.assertEqual((row["kind"], row["target"]), ("grokbot", "grokbot:desktop"))
        self.assertEqual(row["result"], "grok ok 1")
        self.assertIsNone(row["process_exit_code"])
        self.assertIsNotNone(row["duration_sec"])

        # Follow-up reuses bot_id
        status, send_payload = self.call("POST", "/send", {"sid": sid, "text": "second"})
        self.assertEqual(status, 200, send_payload)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "grok ok 2")
        self.assertEqual(calls, [("first", "Bot A"), ("second", "bot-123")])

        # Resume / restart refused
        for route in ("/resume", "/restart"):
            self.assertEqual(self.call("POST", route, {"sid": sid})[0], 400, route)

        # Archive hides session
        self.assertEqual(self.call("POST", "/archive", {"sid": sid})[0], 200)
        self.assertNotIn(sid, self.listed_sessions())

    def test_grokbot_outcomes(self):
        cases = [
            (
                {"status": "needs_input", "bot": "B", "bot_id": "1", "text": "q?", "result": None},
                "waiting_for_input",
                True,
                "FAIL needs_input",
            ),
            (
                {"status": "needs_input", "bot": "B", "bot_id": "1", "text": "RESULT: ask", "result": "ask"},
                "waiting_for_input",
                True,
                "ask",
            ),
            (
                {"status": "done", "bot": "B", "bot_id": "1", "text": "plain reply", "result": None},
                "done",
                False,
                "",
            ),
            (
                {"status": "done", "bot": "B", "bot_id": "1", "text": "", "result": None},
                "failed",
                True,
                "FAIL extract",
            ),
            (
                {"status": "timeout", "bot": "B", "bot_id": "1", "text": "partial", "result": None},
                "failed",
                True,
                "FAIL timeout after 600s",
            ),
            (
                {"status": "timeout", "bot": "B", "bot_id": "1", "text": "RESULT: late", "result": "late"},
                "failed",
                True,
                "late",
            ),
        ]
        for ret, activity, found, expected_result in cases:
            self.mod.grokbot_desktop.run_turn = lambda *_a, _ret=ret, **_kw: _ret
            sid = self.start("grokbot:desktop")
            self.assertEqual(self.wait(sid), activity, ret)
            res = self.result(sid)
            self.assertEqual((res["found"], res["result"]), (found, expected_result), ret)
            if not found:
                self.assertEqual(self.show(sid)["markdown"], "plain reply")

        def boom(*_a, **_kw):
            raise RuntimeError("bridge offline")

        self.mod.grokbot_desktop.run_turn = boom
        sid = self.start("grokbot:desktop")
        self.assertEqual(self.wait(sid), "failed")
        self.assertEqual(self.result(sid)["result"], "FAIL bridge offline")

    def test_grokbot_busy_limit_stop_and_stop_all(self):
        started = threading.Event()

        def blocking_turn(prompt, bot_query=None, timeout=None, settle=None, on_started=None, stop_event=None):
            if on_started:
                on_started({"bot": "B", "bot_id": "bot-9"})
            started.set()
            stop_event.wait(10)
            return {
                "status": "stopped",
                "bot": "B",
                "bot_id": "bot-9",
                "key": "k",
                "text": "",
                "result": None,
            }

        self.mod.grokbot_desktop.run_turn = blocking_turn

        sid = self.start("grokbot:desktop")
        self.assertTrue(started.wait(5))
        self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 409)
        self.assertEqual(
            self.call("POST", "/start", {"target": "grokbot:desktop", "text": "y"})[0], 429
        )
        began = time.monotonic()
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertLess(time.monotonic() - began, 4)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")

        started.clear()
        sid2 = self.start("grokbot:desktop")
        self.assertTrue(started.wait(5))
        self.mod.stop_all("paihuo stopped")
        self.assertEqual(self.wait(sid2), "failed")
        self.assertEqual(self.result(sid2)["result"], "FAIL paihuo stopped")

    def test_gemini_lifecycle_multiturn_and_stop(self):
        calls = []
        started = threading.Event()

        def fake_run_turn(
            prompt,
            target_id=None,
            tab_url=None,
            create_new=True,
            timeout=None,
            settle=None,
            port=None,
            on_started=None,
            stop_event=None,
            model=None,
            effort=None,
        ):
            calls.append((prompt, target_id, tab_url, create_new, model, effort))
            if on_started:
                on_started({"target_id": "tab-42"})
            if prompt == "block":
                started.set()
                stop_event.wait(10)
                return {
                    "status": "stopped",
                    "target_id": "tab-42",
                    "url": "https://gemini.google.com/app/c1",
                    "text": "",
                    "images": [],
                    "result": None,
                }
            return {
                "status": "done",
                "target_id": "tab-42",
                "url": "https://gemini.google.com/app/c1",
                "text": "answer %d\nRESULT: gem ok %d" % (len(calls), len(calls)),
                "images": [],
                "result": "gem ok %d" % len(calls),
            }

        self.mod.gemini_web.run_turn = fake_run_turn

        status, payload = self.call(
            "POST",
            "/start",
            {
                "target": "gemini:web",
                "text": "first",
                "folder": "/tmp",
                "model": "pro",
                "effort": "high",
            },
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["ignored"], ["folder"])
        sid = payload["sid"]
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "gem ok 1")
        row = self.listed_sessions()[sid]
        self.assertEqual((row["kind"], row["target"]), ("gemini", "gemini:web"))

        # Multi-turn send reuses target_id/tab_url and create_new=False
        self.assertEqual(
            self.call(
                "POST",
                "/send",
                {"sid": sid, "text": "second", "model": "neon", "effort": "low"},
            )[0],
            200,
        )
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "gem ok 2")
        self.assertEqual(
            calls,
            [
                ("first", None, None, True, "pro", "high"),
                ("second", "tab-42", "https://gemini.google.com/app/c1", False, "neon", "low"),
            ],
        )

        # Resume / restart refused
        for route in ("/resume", "/restart"):
            self.assertEqual(self.call("POST", route, {"sid": sid})[0], 400, route)

        # Blocking turn: 409, 429, /stop
        self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "block"})[0], 200)
        self.assertTrue(started.wait(5))
        self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "again"})[0], 409)
        self.assertEqual(
            self.call("POST", "/start", {"target": "gemini:web", "text": "other"})[0], 429
        )
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")

        # Archive hides session
        self.assertEqual(self.call("POST", "/archive", {"sid": sid})[0], 200)
        self.assertNotIn(sid, self.listed_sessions())

    def test_doubao_lifecycle_and_oneshot(self):
        calls = []

        def fake_run_turn(prompt, timeout=None, on_started=None, stop_event=None, port=None, profile_dir=None):
            calls.append(prompt)
            return {
                "status": "done",
                "port": 9334,
                "text": "working\nRESULT: doubao ok",
                "result": "doubao ok",
            }

        self.mod.doubao_desktop.run_turn = fake_run_turn
        status, payload = self.call(
            "POST",
            "/start",
            {
                "target": "doubao:desktop",
                "text": "first",
                "folder": "/tmp",
                "model": "auto",
                "effort": "high",
            },
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["ignored"], ["folder", "model", "effort"])
        sid = payload["sid"]
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "doubao ok")
        self.assertIn("working", self.show(sid)["markdown"])

        row = self.listed_sessions()[sid]
        self.assertEqual((row["kind"], row["target"]), ("doubao", "doubao:desktop"))
        self.assertEqual(row["result"], "doubao ok")
        self.assertIsNone(row["process_exit_code"])
        self.assertIsNotNone(row["duration_sec"])
        entry = self.mod.load_registry()["sessions"][sid]
        self.assertEqual(entry["result"], "doubao ok")
        self.assertNotIn("working", entry["result"])
        self.assertEqual(calls, ["first"])

        # One-shot Q&A: /send, /resume, /restart refused
        self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "second"})[0], 400)
        for route in ("/resume", "/restart"):
            self.assertEqual(self.call("POST", route, {"sid": sid})[0], 400, route)

        # Archive hides session
        self.assertEqual(self.call("POST", "/archive", {"sid": sid})[0], 200)
        self.assertNotIn(sid, self.listed_sessions())

    def test_doubao_outcomes(self):
        cases = [
            (
                {"status": "needs_input", "port": 9334, "text": "q?", "result": None},
                "waiting_for_input",
                True,
                "FAIL needs_input",
            ),
            (
                {"status": "done", "port": 9334, "text": "plain reply", "result": None},
                "done",
                False,
                "",
            ),
            (
                {"status": "done", "port": 9334, "text": "", "result": None},
                "failed",
                True,
                "FAIL extract",
            ),
            (
                {"status": "timeout", "port": 9334, "text": "partial", "result": None},
                "failed",
                True,
                "FAIL timeout after 600s",
            ),
        ]
        for ret, activity, found, expected_result in cases:
            self.mod.doubao_desktop.run_turn = lambda *_a, _ret=ret, **_kw: _ret
            sid = self.start("doubao:desktop")
            self.assertEqual(self.wait(sid), activity, ret)
            res = self.result(sid)
            self.assertEqual((res["found"], res["result"]), (found, expected_result), ret)
            if not found:
                self.assertEqual(self.show(sid)["markdown"], "plain reply")

        def boom(*_a, **_kw):
            raise RuntimeError("bridge offline")

        self.mod.doubao_desktop.run_turn = boom
        sid = self.start("doubao:desktop")
        self.assertEqual(self.wait(sid), "failed")
        self.assertEqual(self.result(sid)["result"], "FAIL bridge offline")

    def test_doubao_busy_limit_stop_and_stop_all(self):
        started = threading.Event()

        def blocking_turn(prompt, timeout=None, on_started=None, stop_event=None, port=None, profile_dir=None):
            started.set()
            stop_event.wait(10)
            return {"status": "stopped", "port": 9334, "text": "", "result": None}

        self.mod.doubao_desktop.run_turn = blocking_turn
        sid = self.start("doubao:desktop")
        self.assertTrue(started.wait(5))
        self.assertEqual(
            self.call("POST", "/start", {"target": "doubao:desktop", "text": "y"})[0], 429
        )
        began = time.monotonic()
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertLess(time.monotonic() - began, 4)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")

        started.clear()
        sid2 = self.start("doubao:desktop")
        self.assertTrue(started.wait(5))
        self.mod.stop_all("paihuo stopped")
        self.assertEqual(self.wait(sid2), "failed")
        self.assertEqual(self.result(sid2)["result"], "FAIL paihuo stopped")

    def test_a_full_disk_loses_neither_the_end_nor_the_log(self):
        done = {"status": "done", "bot_id": "1", "text": "some words\nRESULT: kept", "result": "kept"}
        for target, module in (
            ("grokbot:desktop", self.mod.grokbot_desktop),
            ("gemini:web", self.mod.gemini_web),
            ("doubao:desktop", self.mod.doubao_desktop),
        ):
            module.run_turn = lambda *_args, **_options: done
            repair = self.full_disk()
            sid = self.start(target)
            self.assertEqual(self.wait(sid), "done", target)
            repair()
            self.mod.record_ends()
            before = self.mod.registry_session(sid), self.show(sid)
            self.assertEqual((before[0]["activity"], before[0]["result"]), ("done", "kept"), target)
            if target != "doubao:desktop":  # It takes no second message.
                with mock.patch.object(self.mod, "save_registry", side_effect=OSError("disk full")):
                    self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 500)
                self.assertEqual((self.mod.registry_session(sid), self.show(sid)), before, target)
                self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": "x"})[0], 200)
                self.assertEqual(self.wait(sid), "done", target)

    def test_an_outcome_that_is_no_json_stops_nothing_else(self):
        self.mod.grokbot_desktop.run_turn = lambda *_a, **_kw: {"status": "done", "bot": object(), "text": "x"}
        sid = self.start("grokbot:desktop")
        self.assertEqual(self.wait(sid), "failed")
        self.assertIn("JSON", self.result(sid)["result"])
        self.assertEqual(self.wait(self.start("cli:echo")), "done")

    def test_unknown_ambiguous_sids_and_cleanup(self):
        self.fake_island("print('island was called')\n")
        for prefix, target in (
            ("grokbot", "grokbot:desktop"),
            ("gemini", "gemini:web"),
            ("doubao", "doubao:desktop"),
        ):
            for suffix in ("aaaa1", "aaaa2"):
                self.mod.record_dispatch(
                    "%s-%s" % (prefix, suffix), target, None, {"kind": prefix}
                )
            for sid, code in (("%s-aaaa" % prefix, 409), ("%s-zzzz" % prefix, 404)):
                for path in ("/stop", "/archive", "/resume", "/restart", "/send"):
                    self.assertEqual(
                        self.call("POST", path, {"sid": sid, "text": "x"})[0], code, path
                    )
                for path in ("/show?sid=", "/show?extract=result&sid=", "/wait?sid="):
                    self.assertEqual(self.call("GET", path + sid)[0], code, path)

            old_sid = "%s-old-0001" % prefix
            old_at = "2020-01-01T00:00:00Z"
            self.mod.record_dispatch(
                old_sid,
                target,
                None,
                {"kind": prefix, "at": old_at, "activity": "done", "expired": True, "settled": True},
            )
            log_path = self.mod.acp_log_path(old_sid)
            with open(log_path, "w", encoding="utf-8") as fh:
                fh.write("old")
            old_ts = time.time() - 10 * 86400
            os.utime(log_path, (old_ts, old_ts))
            self.mod.remove_old_sessions(3)
            self.assertNotIn(old_sid, self.mod.load_registry()["sessions"])
            self.assertFalse(os.path.exists(log_path))

    def test_mcp_drives_both_bridges(self):
        self.mod.grokbot_desktop.run_turn = lambda *_a, **_kw: {
            "status": "done",
            "bot": "G",
            "bot_id": "g1",
            "key": "k",
            "text": "RESULT: mcp grok",
            "result": "mcp grok",
        }
        self.mod.gemini_web.run_turn = lambda *_a, **_kw: {
            "status": "done",
            "target_id": "t1",
            "url": "https://gemini.google.com/app/x",
            "text": "RESULT: mcp gem",
            "images": [],
            "result": "mcp gem",
        }
        self.mod.doubao_desktop.run_turn = lambda *_a, **_kw: {
            "status": "done",
            "port": 9334,
            "text": "RESULT: mcp doubao",
            "result": "mcp doubao",
        }
        for target, expected in (
            ("grokbot:desktop", "mcp grok"),
            ("gemini:web", "mcp gem"),
            ("doubao:desktop", "mcp doubao"),
        ):
            is_err, started = self.mcp_tool("start", {"target": target, "text": "hi"})
            self.assertFalse(is_err)
            sid = started["sid"]
            is_err, waited = self.mcp_tool("wait", {"sid": sid, "timeout": 10})
            self.assertFalse(is_err)
            self.assertEqual(waited["activity"], "done")
            is_err, shown = self.mcp_tool("show", {"sid": sid, "extract": "result"})
            self.assertFalse(is_err)
            self.assertEqual(shown["result"], expected)


class BridgeUnitTest(ServerCase):
    def test_grokbot_helpers_and_ws_safety(self):
        gb = self.mod.grokbot_desktop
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

    def test_gemini_helpers_sanitization_and_ws_safety(self):
        gw = self.mod.gemini_web
        self.assertEqual(gw.CHROME_PROFILE, os.path.join(gw.BASE_DIR, "chrome-profile"))
        self.assertEqual(gw.extract_result("RESULT: one\nRESULT: two"), "two")
        text, imgs = gw._format_reply(
            {"text": "hi", "images": ["https://example.com/a.png"]}
        )
        self.assertIn("![generated](https://example.com/a.png)", text)
        self.assertEqual(imgs, ["https://example.com/a.png"])

        with tempfile.NamedTemporaryFile("w", delete=False) as tf:
            tf.write("9229\n/devtools/browser/abc\n")
            port_file = tf.name
        self.addCleanup(os.unlink, port_file)
        with mock.patch.object(gw, "DEVTOOLS_ACTIVE_PORT_PATHS", (port_file,)):
            self.assertEqual(
                gw._read_devtools_active_port(),
                (9229, "ws://127.0.0.1:9229/devtools/browser/abc"),
            )

        with mock.patch.dict(os.environ, GEMINI_CDP_WS_URL="ws://127.0.0.1:9222/x"):
            st = gw.cdp_status()
            self.assertEqual(st["mode"], "env_ws")
            self.assertEqual(st["ws_url"], "ws://127.0.0.1:9222/x")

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

    def test_an_open_grok_bot_is_never_quit(self):
        gb = self.mod.grokbot_desktop
        commands = []

        def record(args, **_kwargs):
            commands.append(args[0])
            return mock.Mock(returncode=0 if running else 1)

        with mock.patch.object(gb.subprocess, "run", record), mock.patch.object(
            gb.subprocess, "Popen", record
        ), mock.patch.object(gb, "APP_PATH", self.dir), mock.patch.object(
            gb, "list_targets", lambda port=None: None
        ):
            running = True
            with self.assertRaisesRegex(gb.GrokbotError, "Quit it and try again"):
                gb.launch(timeout=0)
            self.assertEqual(commands, ["pgrep"])
            running = False
            with self.assertRaisesRegex(gb.GrokbotError, "never opened"):
                gb.launch(timeout=0)
            self.assertEqual(commands, ["pgrep", "pgrep", "open"])

    def test_doubao_helpers_and_ws_safety(self):
        db = self.mod.doubao_desktop
        self.assertTrue(db.is_chat_url("doubaowork://doubaowork-chat/chat/123"))
        self.assertTrue(db.is_chat_url("chrome://doubao-chat/chat"))
        self.assertFalse(db.is_chat_url("https://example.com"))
        self.assertTrue(db.owns([{"type": "page", "url": "doubaowork://doubaowork-chat/chat"}]))
        self.assertFalse(db.owns([{"type": "page", "url": "https://example.com"}]))
        self.assertFalse(db._line_matches_app("/Library/Input Methods/DoubaoIme.app/Contents/MacOS/DoubaoIme", ""))
        self.assertFalse(db._line_matches_app("/Applications/DoubaoWork.app/Contents/MacOS/DoubaoWork --type=renderer", ""))
        self.assertTrue(db._line_matches_app("/Applications/DoubaoWork.app/Contents/MacOS/DoubaoWork --user-data-dir=/tmp/x", ""))
        self.assertTrue(db._line_matches_app("/Applications/Doubao.app/Contents/MacOS/Doubao", ""))
        self.assertEqual(db.extract_result("a\nRESULT: first\nRESULT: last\n"), "last")
        self.assertIsNone(db.extract_result("no marker"))
        self.assertIsNotNone(db.spent_notice("本月额度已用完，下个月恢复为你服务。\n升级正式订阅"))
        self.assertIsNone(db.spent_notice("这里只是提到额度已用完，但这是一段正常回复。"))

        profile_dir = tempfile.mkdtemp(prefix="paihuo-db-port-")
        self.addCleanup(lambda: os.path.isdir(profile_dir) and __import__("shutil").rmtree(profile_dir, True))
        with open(os.path.join(profile_dir, "DevToolsActivePort"), "w", encoding="utf-8") as fh:
            fh.write("50707\n/devtools/browser/abc\n")
        self.assertEqual(db._profile_active_port(profile_dir), 50707)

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

    def test_an_open_doubao_is_never_quit(self):
        db = self.mod.doubao_desktop
        spawned = []
        with mock.patch.object(db, "APP_PATH", self.dir), mock.patch.object(
            db, "find_running_port", lambda *_a, **_kw: None
        ), mock.patch.object(db, "_port_is_open", lambda _p: False), mock.patch.object(
            db.subprocess, "Popen", lambda args, **_kw: spawned.append(args)
        ):
            with mock.patch.object(
                db, "_running_copies", lambda: ["/Applications/DoubaoWork.app/Contents/MacOS/DoubaoWork"]
            ):
                with self.assertRaisesRegex(db.DoubaoError, "Quit it and try again") as raised:
                    db.launch(timeout=0, profile_dir=os.path.join(self.dir, "doubao-profile"))
                self.assertIn(self.dir, str(raised.exception))  # Which app has to be quit.
            self.assertEqual(spawned, [])
            with mock.patch.object(db, "_running_copies", lambda: []):
                with self.assertRaisesRegex(db.DoubaoError, "never opened"):
                    db.launch(timeout=0, profile_dir=os.path.join(self.dir, "doubao-profile"))
            self.assertEqual(len(spawned), 1)

    def test_the_other_doubao_app_does_not_matter(self):
        """Doubao and Doubao Work are two apps, and only one of them is started."""
        db = self.mod.doubao_desktop
        work = "/Applications/DoubaoWork.app/Contents/MacOS/DoubaoWork"
        plain = "/Applications/Doubao.app/Contents/MacOS/Doubao"
        listed = mock.Mock(returncode=0, stdout="/sbin/launchd\n%s\n%s --x\n" % (work, plain))
        for app, copies in (
            ("/Applications/DoubaoWork.app", [work]),
            (work, [work]),
            ("/Applications/Doubao.app", [plain + " --x"]),
            ("/opt/other", [work, plain + " --x"]),  # Nobody knows which one that is.
        ):
            with mock.patch.object(db, "APP_PATH", app), mock.patch.object(
                db.subprocess, "run", lambda *_a, **_kw: listed
            ):
                self.assertEqual(db._running_copies(), copies, app)


class GeminiTabTest(ServerCase):
    """Which tab a turn uses, with a browser that is only a list of tabs."""

    HOME = "https://gemini.google.com/app"
    MINE = HOME + "/mine"

    def connect(self, mode, tabs, **kwargs):
        """The id of the tab that was used, and the address that was opened."""
        gw, opened = self.mod.gemini_web, []

        def open_tab(url):
            opened.append(url)
            if not kwargs.get("create_new"):  # In this case it does not show up in the list, and nobody waits for ever.
                rows.append({"type": "page", "id": "new", "url": url, "webSocketDebuggerUrl": socket_url})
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
            gw,
            _WS=mock.Mock(),
            cdp_status=lambda port=None: status,
            list_targets=lambda port=None: rows,
            _create_tab_http=lambda port, url: {
                "id": open_tab(url),
                "webSocketDebuggerUrl": socket_url,
            },
        ), mock.patch.object(gw.CDP, "send", send):
            return gw.connect_tab(**kwargs)[1], opened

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
                (foreign, {"create_new": True}, ("new", [self.HOME])),
            ):
                with self.subTest(mode=mode, kwargs=kwargs):
                    self.assertEqual(self.connect(mode, tabs, **kwargs), expected)

    def test_a_tab_that_is_gone_without_an_address(self):
        gw = self.mod.gemini_web
        for mode in ("http", "active_port"):
            with self.assertRaisesRegex(gw.GeminiWebError, "tab .* is gone"):
                self.connect(mode, [("a", self.HOME)], target_id="old")


if __name__ == "__main__":
    unittest.main()
