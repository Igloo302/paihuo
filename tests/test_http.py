"""Authentication, input validation and file modes."""

import http.client
import json
import os
import socket
import stat
import threading
import time
import unittest
import urllib.request
from unittest import mock

from tests.harness import ServerCase, http_json, load_module


class HttpTest(ServerCase):
    def test_it_starts_without_looking_up_a_host_name(self):
        """On some Macs this takes half a minute."""
        with mock.patch("socket.getfqdn", side_effect=AssertionError("a lookup")):
            self.mod.listen(0).server_close()

    def test_health_needs_no_key_and_everything_else_does(self):
        self.assertEqual(http_json(self.port, "GET", "/health")[0], 200)
        self.assertEqual(http_json(self.port, "GET", "/sessions")[0], 401)
        self.assertEqual(http_json(self.port, "POST", "/start", {})[0], 401)

    def test_the_server_names_its_version(self):
        with urllib.request.urlopen("http://127.0.0.1:%d/health" % self.port) as resp:
            server = resp.headers["Server"].strip()
        self.assertEqual(server, "paihuo/" + self.mod.VERSION)

    def test_wrong_keys_get_401_even_when_not_ascii(self):
        for key in ("nope", "\u00e9\u00e9", "\u5bc6\u94a5"):
            self.assertEqual(self.call("GET", "/usage", key=key)[0], 401, key)

    def test_the_word_bearer_may_be_written_in_any_case(self):
        for header, status in (
            ("bearer " + self.mod.API_KEY, 200),
            ("BEARER  " + self.mod.API_KEY, 200),
            ("bearer nope", 401),
            ("Bearer", 401),
            ("Bearer ", 401),
            ("Basic " + self.mod.API_KEY, 401),
            ("Bearer" + self.mod.API_KEY, 401),
            (self.mod.API_KEY, 401),
        ):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            conn.request("GET", "/targets", headers={"Authorization": header})
            self.assertEqual(conn.getresponse().status, status, header[:7])
            conn.close()

    def test_bad_numbers_get_400(self):
        for path in (
            "/earlier?limit=%C2%B2",
            "/earlier?limit=0",
            "/history?limit=0",
            "/history?since=not-a-date",
            "/find?q=x&timeout=%C2%B2",
            "/wait?sid=acp-x&timeout=%C2%B2",
            "/show?sid=acp-x&limit=-1",
            "/show?sid=acp-x&offset=%C2%B2",
            "/inbox?limit=" + "9" * 5000,
        ):
            self.assertEqual(self.call("GET", path)[0], 400, path[:40])

    def test_a_clipped_start_response_is_flagged(self):
        self.fake_island("print(json.dumps({'sid': 'isl-000001', 'x': 'y' * 9000}))\n")
        body = {"target": "claude", "text": "x"}
        payload = self.call("POST", "/start", body)[1]
        self.assertEqual(payload["sid"], "isl-000001")
        self.assertTrue(payload["truncated"])

    def test_very_large_numbers_are_capped(self):
        self.fake_island("print(json.dumps(args))\n")
        big = "9" * 30
        payload = self.call("GET", "/earlier?limit=" + big)[1]
        self.assertEqual(json.loads(payload["stdout"]), ["earlier", "--limit", "50"])
        sid = self.start("mock")
        self.wait(sid)
        path = "/show?sid=%s&limit=%s" % (sid, big)
        self.assertEqual(self.call("GET", path)[0], 200)

    def test_a_number_that_takes_minutes_to_read_is_refused(self):
        raw = b'{"target": "acp:ok", "text": "x", "n": ' + b"9" * 5000 + b"}"
        status, payload = self.call("POST", "/start", raw=raw)
        self.assertEqual((status, payload), (400, {"error": "invalid json"}))
        for path in ("/mcp", "/a2a/acp:ok/"):
            payload = self.call("POST", path, raw=raw)[1]
            self.assertEqual(payload["error"]["code"], -32700, path)

    def test_deep_nesting_is_invalid_json(self):
        deep = b"[" * 490000 + b"]" * 490000
        raw = b'{"target": "acp:mock", "text": "x", "n": ' + deep + b"}"
        for path in ("/start", "/send", "/stop", "/nothing"):
            status, payload = self.call("POST", path, raw=raw)
            self.assertEqual((status, payload), (400, {"error": "invalid json"}), path)
        self.assertEqual(self.call("GET", "/targets")[0], 200)

    def test_silent_connections_are_dropped(self):
        self.assertEqual(self.mod.Handler.timeout, self.mod.SOCKET_TIMEOUT_SEC)
        self.mod.Handler.timeout = 0.3
        with socket.create_connection(("127.0.0.1", self.port), timeout=5) as sock:
            self.assertEqual(sock.recv(1), b"")

    def test_a_large_request_with_a_wrong_key_still_sees_its_401(self):
        body = {"target": "acp:mock", "text": "x" * 900000}
        for _ in range(10):
            self.assertEqual(self.call("POST", "/start", body, key="wrong")[0], 401)

    def test_a_wrong_key_is_refused_before_the_body_is_there(self):
        for length in ("Content-Length: 10", "Transfer-Encoding: chunked"):
            head = "POST /start HTTP/1.1\r\nHost: x\r\n%s\r\n\r\n" % length
            answer = b""
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
                sock.sendall(head.encode("ascii"))
                while not answer.endswith(b"}"):
                    piece = sock.recv(1000)
                    self.assertTrue(piece, answer)
                    answer += piece
                self.assertEqual(sock.recv(1), b"")
            self.assertIn(b" 401 ", answer.splitlines()[0])
            self.assertTrue(answer.endswith(b'{"error": "unauthorized"}'))

    def test_unknown_run_is_404(self):
        self.assertEqual(self.call("GET", "/wait?run=typo&timeout=1")[0], 404)

    def test_an_island_session_that_disappeared_ends_the_run_wait(self):
        self.fake_island("print(json.dumps({'sessions': []}))\n")
        self.mod.WAIT_MISSING_SEC = 0.3
        self.mod.record_dispatch("isl-000001", "claude", "batch")
        payload = self.call("GET", "/wait?run=batch&timeout=5")[1]
        self.assertFalse(payload["timed_out"])
        [row] = payload["sessions"]
        self.assertEqual((row["sid"], row["activity"]), ("isl-000001", "missing"))

    def test_requests_that_wait_share_the_questions_to_island(self):
        log = os.path.join(self.dir, "island.log")
        row = {"sid": "isl-000001", "activity": "processing"}
        self.fake_island(
            "import time\nwith open(%r, 'a') as fh:\n    fh.write('x')\n"
            "time.sleep(0.3)\nprint(json.dumps({'sessions': [%r]}))\n" % (log, row)
        )
        self.mod.WAIT_POLL_SEC = 1
        self.mod.record_dispatch("isl-000001", "claude", "batch")
        for query in ("sid=isl-000001", "run=batch"):
            path = "/wait?timeout=2&" + query
            answers = self.together(20, lambda: self.call("GET", path))
            for status, payload in answers:
                self.assertEqual((status, payload["timed_out"]), (200, True), payload)
            # Each request looks twice at least.
            self.assertLess(os.path.getsize(log), 30, query)
            os.unlink(log)

    def test_a_wait_does_not_get_an_answer_from_before_it_began(self):
        """It may come after a /send, and the old answer does not know of that."""
        running, go_on, count = threading.Event(), threading.Event(), []

        def run_island(*_args, **_options):
            count.append(1)
            number = len(count)
            if number == 1:
                running.set()
                go_on.wait(20)
            row = {"sid": "isl-000001", "activity": "done", "duration_sec": number}
            return 0, json.dumps({"sessions": [row]}), "", False

        self.mod.run_island = run_island
        answers = {}

        def wait(name):
            answers[name] = self.mod.exec_wait_sid("isl-000001", 5)[1]["duration_sec"]

        threads = [threading.Thread(target=wait, args=(name,)) for name in "ab"]
        threads[0].start()
        self.assertTrue(running.wait(20))
        threads[1].start()
        time.sleep(0.2)
        go_on.set()
        for thread in threads:
            thread.join()
        self.assertEqual(answers, {"a": 1, "b": 2})

    def test_run_wait_matches_short_island_sids(self):
        self.fake_island(
            "print(json.dumps({'sessions': [{'sid': 'isl-000001-full',"
            " 'activity': 'done'}]}))\n"
        )
        self.mod.record_dispatch("isl-000001", "claude", "batch")
        payload = self.call("GET", "/wait?run=batch&timeout=2")[1]
        self.assertEqual(payload["sessions"][0]["activity"], "done")

    def test_unknown_or_ambiguous_acp_sids_never_reach_island(self):
        self.fake_island("print('island was called')\n")
        for sid in ("acp-aaaa1", "acp-aaaa2"):
            self.mod.record_dispatch(sid, "acp:mock", None, {"kind": "acp"})
        for sid, code in (("acp-aaaa", 409), ("acp-zzzz", 404)):
            for path in ("/stop", "/archive", "/resume", "/restart", "/send"):
                body = {"sid": sid, "text": "x"}
                self.assertEqual(self.call("POST", path, body)[0], code, path)
            for path in ("/show?sid=", "/show?extract=result&sid=", "/wait?sid="):
                self.assertEqual(self.call("GET", path + sid)[0], code, path)

    def test_ignored_options_are_named(self):
        for target in ("acp:ok", "cli:echo"):
            body = {"target": target, "text": "x", "model": "m", "effort": "high"}
            self.assertEqual(
                self.call("POST", "/start", body)[1]["ignored"], ["model", "effort"]
            )

    def test_flags_accept_the_usual_spellings(self):
        self.fake_island("print(json.dumps(args))\n")
        for value, sent in ((1, True), (True, True), ("false", False), (0, False)):
            body = {"sid": "isl-000001", "text": "x", "steer": value}
            args = json.loads(self.call("POST", "/send", body)[1]["stdout"])
            self.assertEqual("--steer" in args, sent, value)
            body = {"target": "claude", "text": "x", "report": value}
            args = json.loads(self.call("POST", "/start", body)[1]["stdout"])
            self.assertEqual("RESULT:" in args[2], sent, value)
        args = json.loads(self.call("GET", "/tasks?pending=True")[1]["stdout"])
        self.assertIn("--pending", args)

    def test_find_timeout_is_capped(self):
        self.fake_island("print(json.dumps(args))\n")
        payload = self.call("GET", "/find?q=x&timeout=999999999")[1]
        self.assertEqual(json.loads(payload["stdout"])[-1], "600")

    def test_a_query_may_be_plain_utf8(self):
        """As curl sends it. Python takes some of these bytes for spaces."""
        self.fake_island("print(json.dumps(args))\n")
        for asked, words in (("派活", "派活"), ("登入+删%E9%99%A4", "登入 删除")):
            head = "GET /find?q=%s HTTP/1.1\r\nAuthorization: Bearer %s\r\n\r\n"
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
                sock.sendall((head % (asked, self.mod.API_KEY)).encode("utf-8"))
                with sock.makefile("rb") as answer:
                    head, _blank, body = answer.read().partition(b"\r\n\r\n")
            self.assertIn(b" 200 ", head.splitlines()[0])
            args = json.loads(json.loads(body.decode("utf-8"))["stdout"])
            self.assertEqual(args[:2], ["find", words])

    def test_nul_in_island_text_is_an_error_not_a_crash(self):
        self.fake_island("print('island was called')\n")
        body = {"target": "claude", "text": "a\0b"}
        status, payload = self.call("POST", "/start", body)
        self.assertEqual((status, payload["exit_code"]), (200, 127))
        self.assertIn("null", payload["stderr"])

    def test_unexpected_errors_become_a_500_response(self):
        def boom():
            raise RuntimeError("private detail")

        self.mod.load_registry = boom
        status, payload = self.call("GET", "/wait?sid=acp-x")
        self.assertEqual((status, payload), (500, {"error": "internal error"}))

    def test_state_files_are_private(self):
        old = os.umask(0)
        self.addCleanup(os.umask, old)
        seen = []
        real = os.replace

        def spy(src, dst):
            seen.append((os.path.basename(dst), stat.S_IMODE(os.stat(src).st_mode)))
            real(src, dst)

        self.mod.os.replace = spy
        self.addCleanup(setattr, os, "replace", real)
        self.wait(self.start("ok"))
        self.assertTrue(seen)
        self.assertEqual({mode for _name, mode in seen}, {0o600}, seen)
        for name in os.listdir(self.mod.LOGS_DIR):
            mode = os.stat(os.path.join(self.mod.LOGS_DIR, name)).st_mode
            self.assertEqual(stat.S_IMODE(mode), 0o600, name)

    def test_a_readable_key_file_is_tightened(self):
        os.chmod(self.mod.KEY_PATH, 0o644)
        load_module(self.dir)
        self.assertEqual(stat.S_IMODE(os.stat(self.mod.KEY_PATH).st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
