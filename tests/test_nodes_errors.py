"""Nodes: the config, the requests that go out, and everything that can go wrong."""

import json
import os
import re
import shutil
import signal
import ssl
import stat
import subprocess
import tempfile
import threading
import time
import unittest
import uuid
from urllib.parse import quote

from tests.harness import ROOT
from tests.test_a2a_client import OPENSSL_CONFIG
from tests.test_nodes import CUT, LIMIT, NODE_KEY_ENV, ROUTES
from tests.test_nodes import Later, Machine, NodeCase, Reply, said, until

SEND = ("POST", "/send")
SHOW = ("GET", "/show?sid=")
WAIT = ("GET", "/wait?timeout=60&sid=")
LISTS = ("/targets", "/sessions", "/pending")
START = {"target": "box/cli:stub", "text": "x"}
INVALID = "invalid answer from node"


class StubCase(NodeCase):
    """The mac alone, with a script for each node."""

    TOKYO = False

    def states(self, path="/targets"):
        """What /targets or /sessions says about each node."""
        return self.rows(path)[0].get("nodes")

    def assertFails(self, answer, status, error):
        self.assertEqual((answer[0], answer[1].get("error")), (status, error), answer)


class ConfigTest(StubCase):
    ENV = {
        NODE_KEY_ENV: " k-from-the-environment ",
        "PAIHUO_TEST_EMPTY": " ",
        "PAIHUO_TEST_TWO_WORDS": "two words",
    }

    def test_which_entries_are_used(self):
        stub, second = self.stub(), self.stub()
        good = self.node("good", stub)
        bad = ["text", None, dict(good, name=None)]
        names = ("", " ", "a/b", "-a", "_a", ".a", "a.b", "a b", "\u00fc", "a" * 33, 7)
        bad += [dict(good, name=name) for name in names]
        for url in (
            None,
            7,
            "",
            stub.url[len("http://") :],
            "ftp://127.0.0.1/",
            "http:///path",
            "http://user:pw@127.0.0.1/",
            stub.url + "/#part",
            stub.url + "/a b",
            "http://127.0.0.1:port/",
            "http://127.0.0.1:99999/",
        ):
            bad.append(dict(good, name="bad", url=url))
        for fields in (
            {"token_file": None},  # Every paihuo needs a key.
            {"token_file": ""},
            {"token_file": ["x"]},
            {"token_file": None, "token_env": 5},
            {"token_env": NODE_KEY_ENV},  # One of them, not both.
            {"allow_http": "yes"},
        ):
            bad.append(dict(good, name="bad", **fields))
        longest = "A" + "b-_9" * 7 + "xyz"
        more = [dict(good, name="0"), dict(good, name=longest)]
        again = self.node("good", second)
        self.mac.write("good.token", stub.key)
        self.mac.nodes(*(bad + [good] + more + [again]))
        self.assertEqual(self.states(), {"good": "ok", "0": "ok", longest: "ok"})
        self.assertEqual(len(longest), 32)
        self.assertEqual(second.seen, [])

    def test_a_name_never_has_a_space_or_a_line_break(self):
        entry = self.node("good", self.stub())
        names = ("a\n", " a", "a ")
        self.mac.nodes(entry, *[dict(entry, name=name) for name in names])
        states = self.states()
        self.assertEqual((states or {}).get("good"), "ok")
        for name in states:
            self.assertRegex(name, r"\A[A-Za-z0-9][A-Za-z0-9_-]*\Z")

    def test_a_literal_key_is_refused_without_showing_it(self):
        good, literal = self.stub(), self.stub()
        self.mac.secrets.add(literal.key)
        for field in ("token", "key"):
            name = "has-" + field
            entry = dict(self.node(name, literal), **{field: literal.key})
            self.mac.nodes(entry, self.node("good", good))
            self.assertEqual(self.states(), {"good": "ok"}, field)
            lines = [line for line in self.mac.stderr().splitlines() if name in line]
            self.assertTrue(lines, "nothing about it on stderr")
        self.assertEqual(literal.seen, [])

    def test_where_the_key_comes_from(self):
        stub = self.stub()
        entry = self.node("box", stub)
        with open(os.path.join(self.mac.home, "home.token"), "w") as fh:
            fh.write(stub.key + "\nsecond line\n")
        for path in ("~/home.token", "box.token", self.mac.path("box.token")):
            self.mac.nodes(dict(entry, token_file=path))
            self.assertEqual(self.states(), {"box": "ok"}, path)
        stub = self.stub()
        stub.key = self.ENV[NODE_KEY_ENV].strip()
        self.mac.secrets.add(stub.key)
        entry = {"name": "env", "url": stub.url + "/", "token_env": NODE_KEY_ENV}
        self.mac.nodes(entry)
        self.assertEqual(self.states(), {"env": "ok"})
        self.assertTrue(all(stub.seen for stub in self.stubs))

    def test_without_the_key_nothing_is_sent(self):
        stub = self.stub()
        self.mac.write("empty.token", "\nsecond line")
        for source in (
            {"token_env": "PAIHUO_TEST_NOT_SET"},
            {"token_env": "PAIHUO_TEST_EMPTY"},
            {"token_env": "PAIHUO_TEST_TWO_WORDS"},
            {"token_file": "empty.token"},
            {"token_file": "not-there.token"},
        ):
            self.mac.nodes(dict({"name": "box", "url": stub.url}, **source))
            state = (self.states() or {}).get("box")
            self.assertTrue(state and state != "ok", (source, state))
            status, payload = self.mac.call("POST", "/start", START)
            self.assertEqual(status, 502, payload)
            self.assertTrue(payload["error"])
        self.assertEqual(stub.seen, [])

    def test_plain_http_to_another_machine(self):
        """0.0.0.0 leads to this computer, but it is not a loopback address."""
        stub = self.stub()
        entry = dict(self.node("box", stub), url="http://0.0.0.0:%d" % stub.port)
        self.mac.nodes(entry)
        self.assertNotIn((self.states() or {}).get("box"), (None, "", "ok"))
        status, payload = self.mac.call("POST", "/start", START)
        self.assertEqual(status, 502, payload)
        self.assertEqual(stub.seen, [])
        self.mac.nodes(dict(entry, allow_http=True))
        self.assertEqual(self.states(), {"box": "ok"})
        # Our own key is for nobody else.
        stub = self.stub()
        entry.update(url="http://0.0.0.0:%d" % stub.port, token_file="api-key.txt")
        self.mac.nodes(dict(entry, allow_http=True))
        self.assertNotIn((self.states() or {}).get("box"), (None, "", "ok"))
        self.assertEqual(stub.seen, [])

    def test_a_broken_file_is_like_an_empty_one(self):
        good = self.node("box", self.stub())
        self.mac.nodes()
        empty = self.mac.call("GET", "/targets")
        for text in ("", "{", '{"name": "box"}', "[" * 100000, "null", "5"):
            self.mac.write("nodes.json", text)
            self.assertEqual(self.mac.call("GET", "/targets"), empty, text[:20])
            counts = self.mac.call("GET", "/health")[1]["targets"]
            self.assertEqual(counts.get("nodes"), 0, text[:20])
        self.mac.nodes(good)
        self.assertEqual(self.states(), {"box": "ok"})

    def test_the_files_of_the_repository(self):
        example = os.path.join(ROOT, "nodes.example.json")
        self.assertTrue(os.path.exists(example), "no nodes.example.json")
        shutil.copy(example, self.mac.path("nodes.json"))
        with open(example, encoding="utf-8") as fh:
            entries = json.load(fh)
        self.assertGreater(len(entries), 0)
        count = self.mac.call("GET", "/health")[1]["targets"].get("nodes")
        self.assertEqual(count, len(entries))
        with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as fh:
            self.assertIn("nodes.json", fh.read().splitlines())


class RequestTest(StubCase):
    """What a node gets to see."""

    def test_the_task_goes_out_as_it_is(self):
        stub = self.box()
        task = {"text": " do it \n", "report": True, "folder": "~/no/such"}
        task.update(model="m", effort="high")
        body = dict(task, target="box/cli:stub", run="night")
        status, payload = self.mac.call("POST", "/start", body)
        self.assertEqual((status, payload.get("sid")), (200, "box/cli-stub-1"), payload)
        self.assertEqual((payload["node"], payload["run"]), ("box", "night"))
        [request] = stub.seen
        self.assertEqual((request.method, request.path), ("POST", "/start"))
        sent = {k: v for k, v in request.body.items() if v is not None}
        self.assertEqual(sent, dict(task, target="cli:stub"))

    def test_the_run_is_checked_here(self):
        stub = self.box()
        for run in (5, "", " "):
            answer = self.mac.call("POST", "/start", dict(START, run=run))
            self.assertEqual(answer, (400, {"error": "run must be a string"}))
        self.assertEqual(stub.seen, [])

    def test_a_value_that_is_too_deep_to_pass_on(self):
        """It can be read here, but not written again for the node."""
        self.box()
        key = {"Authorization": "Bearer " + self.mac.key}
        seen = set()
        # The limit is near 1000 in old versions of Python and far higher in new ones.
        for depth in list(range(950, 1000)) + [60000, 70000, 90000, 130000]:
            deep = b'{"a":' * depth + b"1" + b"}" * depth
            for path, fields in (
                ("/start", b'"target": "box/cli:stub", "folder": '),
                ("/send", b'"sid": "box/cli-1", "steer": '),
            ):
                raw = b'{"text": "x", ' + fields + deep + b"}"
                status, answer = self.mac.raw("POST", path, raw, key)
                seen.add((path, status))
                if status == 400:
                    self.assertEqual(json.loads(answer), {"error": "invalid json"})
        good_and_bad = {("/start", 200), ("/send", 404), ("/start", 400), ("/send", 400)}
        self.assertEqual(seen, good_and_bad)

    def test_a_start_that_gave_no_session(self):
        stub = self.box()
        output = {"exit_code": 1, "stdout": "", "stderr": "no such agent"}
        stub.script["/start"] = [output]
        answer = self.mac.call("POST", "/start", dict(START, run="empty"))
        self.assertEqual(answer[0], 200, answer)
        self.assertEqual({k: answer[1].get(k) for k in output}, output)
        self.assertEqual(answer[1].get("node"), "box")
        self.assertNotIn("sid", answer[1])
        self.assertEqual(self.mac.call("GET", "/wait?run=empty&timeout=5")[0], 404)

    def test_a_sid_arrives_as_the_node_calls_it(self):
        stub = self.box()
        for sid in ("a/b", "x&limit=9", "x y#z?", "\u00fc", "%41", "a+b"):
            self.assertEqual(self.ask(SHOW, "box/" + sid)[0], 404, sid)
            query = stub.seen[-1].query
            self.assertEqual((query["sid"], query.get("limit") == "9"), (sid, False))
            self.assertEqual(self.ask(SEND, "box/" + sid)[0], 404, sid)
            body = stub.seen[-1].body
            self.assertEqual((body["sid"], body["text"]), (sid, "more"))
        for route in ROUTES:
            self.ask(route, "box/x HTTP/1.1\r\nX-Evil: 1\r\n")
        self.assertEqual([r for r in stub.seen if r.headers.get("X-Evil")], [])

    def test_what_the_other_routes_send(self):
        stub = self.box()
        stub.change("cli-1")
        body = {"sid": "box/cli-1", "text": "more", "steer": True}
        status, payload = self.mac.call("POST", "/send", body)
        self.assertEqual((status, payload.get("sid")), (200, "box/cli-1"), payload)
        self.assertEqual(stub.seen[-1].body, dict(body, sid="cli-1"))
        for path in ("/stop", "/archive", "/open", "/resume", "/restart"):
            status, payload = self.mac.call("POST", path, {"sid": "box/cli-1"})
            self.assertEqual((status, payload.get("exit_code")), (200, 0), payload)
            seen = stub.seen[-1]
            self.assertEqual((seen.path, seen.body["sid"]), (path, "cli-1"))
        self.mac.call("GET", "/show?sid=box/cli-1&limit=3&offset=2")
        query = {"sid": "cli-1", "limit": "3", "offset": "2"}
        self.assertEqual(stub.seen[-1].query, query)
        self.mac.call("GET", "/show?sid=box/cli-1&extract=result")
        query = stub.seen[-1].query
        self.assertEqual((query["sid"], query.get("extract")), ("cli-1", "result"))

    def test_a_name_that_is_no_node(self):
        """Everything is as without nodes, to the last byte."""
        entry = self.node("box", self.stub())
        requests = [SHOW[1] + "nowhere/cli-1", "/wait?timeout=1&sid=Box/cli-1"]
        requests = [("GET", target, None) for target in requests]
        for target in ("nowhere/cli:stub", "Box/cli:stub", "cli:box/x", "/box", "box"):
            requests.append(("POST", "/start", {"target": target, "text": "x"}))
        for path in ("/send", "/stop", "/archive", "/resume"):
            requests.append(("POST", path, {"sid": "nowhere/cli-1", "text": "x"}))
        answers = []
        for nodes in ([], [entry]):
            self.mac.nodes(*nodes)
            headers = {"Authorization": "Bearer " + self.mac.key}
            answers.append([
                self.mac.raw(method, target, body and json.dumps(body), headers)
                for method, target, body in requests
            ])
        self.assertEqual(answers[0], answers[1])
        self.assertEqual(self.stubs[0].seen, [])


class WaitTest(StubCase):
    def ends(self, timeout, sid="box/cli-1"):
        target = "/wait?sid=%s&timeout=%d" % (sid, timeout)
        return self.mac.call("GET", target)

    def test_a_long_wait_goes_out_in_slices(self):
        stub = self.box()
        stub.change("cli-1")
        going_on = {"sid": "cli-1", "activity": "processing", "timed_out": True}
        stub.script["/wait"] = [going_on, going_on, None]
        status, payload = self.ends(600)
        self.assertEqual((status, payload.get("activity")), (200, "done"), payload)
        self.assertEqual((payload["sid"], payload["timed_out"]), ("box/cli-1", False))
        self.assertEqual(payload["duration_sec"], 1.5)
        limits = [int(r.query["timeout"]) for r in stub.seen if r.path == "/wait"]
        self.assertGreaterEqual(len(limits), 3)
        self.assertTrue(all(1 <= limit <= 25 for limit in limits), limits)

    def test_the_caller_says_how_long_it_takes(self):
        stub = self.box()
        stub.change("cli-1", activity="processing")
        for hang in (False, True):
            stub.script["/wait"] = [stub.hold if hang else None]
            began = time.monotonic()
            status, payload = self.ends(1)
            spent = time.monotonic() - began
            self.assertGreater(spent, 0.7, payload)
            self.assertLess(spent, LIMIT / 2)
            if hang:
                self.assertFails((status, payload), 504, "no answer from node")
                continue
            self.assertEqual((status, payload.get("sid")), (200, "box/cli-1"))
            self.assertEqual(payload["activity"], "processing")
            self.assertTrue(payload["timed_out"])

    def test_the_end_is_reported_at_once(self):
        stub = self.box()
        stub.change("cli-1", activity="processing")
        waiting = Later(lambda: self.ends(60))
        until(lambda: "/wait" in stub.paths() or not waiting.is_alive())
        stub.change("cli-1", activity="waiting_for_input")
        status, payload = waiting.answer()
        self.assertEqual((status, payload.get("activity")), (200, "waiting_for_input"))
        self.assertFalse(payload["timed_out"])

    def test_a_node_that_is_away_for_a_moment(self):
        stub = self.box()
        stub.change("cli-1")
        away = threading.Event()

        def go_away(_request):
            stub.shut()
            away.set()
            return CUT

        stub.script["/wait"] = [go_away, None]
        waiting = Later(lambda: self.ends(60))
        until(lambda: away.is_set() or not waiting.is_alive())
        self.assertFails(self.ask(SHOW, "box/cli-1"), 502, "node unreachable")
        stub.open()
        status, payload = waiting.answer()
        self.assertEqual((status, payload.get("activity")), (200, "done"), payload)

    def test_a_node_that_stays_away(self):
        stub = self.box()
        stub.shut()
        began = time.monotonic()
        answer = self.ends(2)
        self.assertGreater(time.monotonic() - began, 1.5, answer)
        self.assertFails(answer, 502, "node unreachable")
        self.assertTrue(answer[1].get("stderr"), answer)


class ErrorTest(StubCase):
    def test_a_node_that_is_offline(self):
        fast = self.stub()
        stub = self.box()
        stub.shut()
        for route in ROUTES[1:]:
            answer = self.ask(route, "box/cli-1")
            self.assertFails(answer, 502, "node unreachable")
            self.assertTrue(answer[1].get("stderr"), route)
        answer = self.mac.call("POST", "/start", dict(START, run="offline"))
        self.assertFails(answer, 502, "node unreachable")
        self.assertEqual(self.mac.call("GET", "/wait?run=offline")[0], 404)
        self.mac.nodes(self.node("box", stub), self.node("fast", fast))
        payload, rows = self.rows("/targets")
        self.assertEqual(payload["nodes"]["fast"], "ok")
        self.assertNotIn(payload["nodes"]["box"], ("", "ok"))
        nodes = [row["node"] for row in rows if "node" in row]
        self.assertEqual(nodes, ["fast"])

    def test_no_answer_after_the_task_went_out(self):
        """It may be running, so it must not go out again."""
        stub = self.box()
        stub.change("cli-1")
        half = Reply(200, b'{"exit_code": 0', Content_Length="900")
        for path, call in (
            ("/start", lambda: self.mac.call("POST", "/start", START)),
            ("/send", lambda: self.ask(SEND, "box/cli-1")),
        ):
            stub.script[path] = [CUT]
            answer = call()
            self.assertFails(answer, 504, "no answer from node")
            self.assertRegex(answer[1]["stderr"], "running")
            self.assertIn("/sessions", answer[1]["stderr"])
            self.assertEqual(stub.paths().count(path), 1)
            stub.script[path] = [half]
            self.assertFails(call(), 504, "no answer from node")
            self.assertEqual(stub.paths().count(path), 2)
        failed, payload = self.tool("start", **START)
        self.assertTrue(failed)
        self.assertEqual(stub.paths().count("/start"), 3)
        self.rows()
        self.assertEqual(stub.paths().count("/start"), 3)

    def test_a_status_that_no_paihuo_gives(self):
        stub = self.box()
        for status in (201, 206, 299):
            stub.script["/start"] = [said(status, sid="cli-1", exit_code=0)]
            answer = self.mac.call("POST", "/start", dict(START, run="odd"))
            self.assertFails(answer, 502, "invalid answer from node")
            self.assertRegex(answer[1]["stderr"], "HTTP %d.*running" % status)
            failed, _payload = self.tool("start", **START)
            self.assertTrue(failed, status)
        self.assertEqual(self.mac.call("GET", "/wait?run=odd")[0], 404)

    def test_answers_that_are_passed_on(self):
        stub = self.box()
        for status in (400, 403, 404, 409, 410, 429, 500, 503):
            reply = said(status, error="e%d" % status, detail=["x", 1])
            for path in ("/start", "/send", "/stop", "/show"):
                stub.script[path] = [reply]
            expected = json.loads(reply.body.decode("utf-8"))
            expected = status, dict(expected, node="box")
            del stub.seen[:]
            self.assertEqual(self.mac.call("POST", "/start", START), expected)
            for route in (SEND, ("POST", "/stop"), SHOW):
                self.assertEqual(self.ask(route, "box/cli-1"), expected, route)
            for path in ("/start", "/send"):
                self.assertEqual(stub.paths().count(path), 1, (path, status))
        stub.script["/wait"] = [said(410, error="gone")]
        answer = self.ask(WAIT, "box/cli-1")
        self.assertEqual(answer, (410, {"error": "gone", "node": "box"}))

    def test_answers_that_cannot_be_used(self):
        other, stub = self.stub(), self.box()
        away = {"Location": other.url + "/targets"}
        body = b'{"sid": "cli-1", "exit_code": 0, "stdout": "", "stderr": ""}'
        huge = b'{"exit_code": 0, "stdout": "%s"}' % (b"x" * 6000000)
        replies = [Reply(code, body, **away) for code in (301, 302, 303, 307, 308)]
        texts = (b"", b"<html>", b"\xff\xfe", b"[1]", b'"x"', b"null", b"[" * 100000)
        replies += [Reply(200, text) for text in texts]
        replies += [Reply(502, b"<html>"), Reply(404, b"no such page")]
        replies += [Reply(200, huge), Reply(200, [huge]), Reply(400, huge)]
        for number, reply in enumerate(replies):
            with self.subTest(number=number, status=reply.status):
                stub.script = {path: [reply] for path in ("/start", "/stop", "/show")}
                before = stub.paths().count("/start")
                answer = self.mac.call("POST", "/start", dict(START, run="invalid"))
                self.assertFails(answer, 502, INVALID)
                self.assertEqual(stub.paths().count("/start"), before + 1)
                for route in (("POST", "/stop"), SHOW):
                    self.assertFails(self.ask(route, "box/cli-1"), 502, INVALID)
        self.assertEqual(other.seen, [])
        self.assertEqual(self.mac.call("GET", "/wait?run=invalid")[0], 404)

    def test_a_chunk_with_a_negative_size(self):
        """To http.client, -1 may mean all that comes, without the limit of 5 MB."""
        stub, sent = self.box(), []

        def endless():
            yield b"-1\r\n"
            for _ in range(60):
                sent.append(1)
                yield b"x" * 1000000

        chunked = {"Transfer_Encoding": "chunked"}
        stub.script["/show"] = [lambda _request: Reply(200, endless(), **chunked)]
        answer = self.ask(SHOW, "box/cli-1")
        self.assertIn(answer[0], (502, 504), answer)
        self.assertLess(len(sent), 40)
        reply = Reply(200, b"-5\r\nhello\r\n0\r\n\r\n", **chunked)
        stub.script = {path: [reply] for path in ("/show", "/targets")}
        answer = self.ask(SHOW, "box/cli-1")
        self.assertIn(answer[0], (502, 504), answer)
        self.assertIn("broken HTTP", self.states()["box"])
        self.assertNotIn("Traceback", self.mac.stderr())

    def test_a_start_with_a_strange_sid(self):
        stub = self.box()
        for sid in (5, None, "", ["x"], {"a": 1}):
            stub.script["/start"] = [{"exit_code": 0, "stdout": "", "sid": sid}]
            status, payload = self.mac.call("POST", "/start", dict(START, run="odd"))
            self.assertIn(status, (200, 502), payload)
            self.assertNotIsInstance(payload.get("sid") or None, str, payload)
        self.assertEqual(len(stub.seen), 5)
        self.assertEqual(self.mac.call("GET", "/wait?run=odd")[0], 404)

    def test_a_slow_node_next_to_a_fast_one(self):
        self.wait(self.start("cli:echo"))
        own = {path: self.rows(path)[1] for path in LISTS}
        hangs, drips, late, fast = [self.stub() for _ in range(4)]
        for stub in (late, fast):
            stub.change("cli-1", attention="question")

        def take_your_time(_request):
            late.closed.wait(2)  # Less than the 5 seconds that a node has.

        def drip(_request):
            def spaces():
                while not drips.closed.wait(0.2):
                    yield b" "

            return Reply(200, spaces())

        hangs.script = {path: [hangs.hold] for path in LISTS}
        drips.script = {path: [drip] for path in LISTS}
        late.script = {path: [take_your_time] for path in LISTS}
        named = zip(("hangs", "drips", "late", "fast"), (hangs, drips, late, fast))
        self.mac.nodes(*[self.node(name, stub) for name, stub in named])
        began = time.monotonic()
        asking = [Later(lambda path=path: self.rows(path)) for path in LISTS]
        for path, later in zip(LISTS, asking):
            payload, rows = later.answer()
            self.assertLess(time.monotonic() - began, LIMIT / 2)
            states = payload.get("nodes") or {}
            for name in ("late", "fast"):
                self.assertEqual(states.get(name), "ok", path)
            for name in ("hangs", "drips"):
                self.assertNotIn(states[name], ("", "ok", None))
            self.assertEqual(rows[:-2], own[path])
            self.assertEqual([row["node"] for row in rows[-2:]], ["late", "fast"], path)

    def test_lists_that_make_no_sense(self):
        odd, fast = self.stub(), self.stub()
        fast.change("cli-1", attention="question")
        own = {path: self.rows(path)[1] for path in LISTS}
        self.mac.nodes(self.node("odd", odd), self.node("fast", fast))
        mixed = [5, None, [], {}, {"id": 5, "sid": 5}, {"id": None, "sid": None}]
        strange = '{"targets": [{"id": "a", "n": %s}], "sessions": [{"sid": "a", "n": %s}]}'
        for clear, reply in (
            (True, Reply(200, b"[]")),
            (True, Reply(200, b"<html>")),
            (True, said(504, error="timeout")),
            (True, said(401, error="unauthorized")),
            (True, {"exit_code": 0, "stdout": "x"}),
            (True, {"stdout": strange % ("NaN", "NaN")}),
            (True, {"stdout": strange % ("1e999", "-1e999")}),
            (False, {}),
            (False, {"stdout": 5}),
            (False, {"stdout": "[]"}),
            (False, {"stdout": '{"targets": 5, "sessions": 5}'}),
            (False, {"stdout": json.dumps({"targets": mixed, "sessions": mixed})}),
        ):
            for path, before in own.items():
                odd.script[path] = [reply]
                payload, rows = self.rows(path)
                states = payload.get("nodes") or {}
                self.assertEqual(states.get("fast"), "ok", (path, reply))
                self.assertIsInstance(states["odd"], str)
                if clear:
                    self.assertNotIn(states["odd"], ("", "ok"), (path, reply))
                    self.assertEqual(len(rows), len(before) + 1)
                self.assertEqual(rows[: len(before)], before)
                field = "id" if path == "/targets" else "sid"
                ids = [row.get(field) for row in rows]
                self.assertTrue(all(isinstance(item, str) for item in ids), ids)

    def test_a_node_that_sends_our_key_back(self):
        """Machine.call() looks for it in every answer, tearDown() in every file."""
        stub, other = self.box(), self.stub()
        escaped = "".join("\\u%04x" % ord(char) for char in stub.key)
        for key in (stub.key, escaped):
            target = {"id": "cli:@", "label": "@", "agent": "@"}
            for path, rows in (
                ("/targets", {"targets": [target]}),
                ("/sessions", {"sessions": [dict(stub_row("cli-@"), result="@")]}),
                ("/pending", {"sessions": [dict(stub_row("cli-@"), attention="@")]}),
                ("/show", {"sid": "cli-1", "markdown": "@", "items": [{"text": "@"}]}),
            ):
                output = {"exit_code": 0, "stderr": "@", "@": "@"}
                output["stdout"] = json.dumps(rows).replace("@", key)
                body = json.dumps(output).replace("@", key).encode("utf-8")
                stub.script[path] = [Reply(200, body)]
            self.assertEqual(self.states(), {"box": "ok"})
            for path in ("/sessions", "/pending"):
                self.assertTrue([r for r in self.rows(path)[1] if r.get("node")], path)
            self.assertEqual(self.ask(SHOW, "box/cli-1")[0], 200)
            for name, fields in (("targets", {}), ("show", {"sid": "box/cli-1"})):
                self.assertFalse(self.tool(name, **fields)[0])
            answer = '{"error": "@", "sid": "cli-@", "activity": "@", "@": ["@"]}'
            answer = answer.replace("@", key).encode("utf-8")
            location = {"Location": "%s/%s" % (other.url, stub.key)}
            for reply in (
                Reply(200, answer.replace(b"error", b"stderr")),
                Reply(400, answer),
                Reply(401, answer),
                Reply(500, answer),
                Reply(500, stub.key.encode("utf-8")),
                Reply(302, answer, **location),
            ):
                stub.script = {path: [reply] for path in ("/start", "/send", "/show")}
                stub.script["/targets"] = [reply]
                self.mac.call("POST", "/start", START)
                self.ask(SEND, "box/cli-1")
                self.ask(SHOW, "box/cli-1")
                self.ask(("GET", "/show?extract=result&sid="), "box/cli-1")
                self.states()
                self.tool("start", **START)
        self.assertEqual(other.seen, [])


def stub_row(sid):
    row = {"sid": sid, "agent": "cli:stub", "activity": "done", "attention": ""}
    return dict(row, preview={"user": "x"}, createdAt="2026-01-02T03:04:05Z")


class MachineTest(NodeCase):
    """Two real machines that restart, get lost and are forgotten."""

    def restart(self, machine, **env):
        machine.stop()
        machine.start(**env)

    def test_a_wrong_key(self):
        self.mac.write("wrong.token", "k-wrong")
        self.mac.secrets.add("k-wrong")
        self.mac.nodes(dict(self.node("tokyo", self.tokyo), token_file="wrong.token"))
        body = {"target": "tokyo/cli:echo", "text": "x"}
        answers = [self.mac.call("POST", "/start", body)]
        answers += [self.ask(route, "tokyo/cli-1") for route in ROUTES]
        for status, payload in answers:
            self.assertEqual(status, 502, payload)
            self.assertEqual(payload["error"], "node refused the key")
            self.assertEqual(payload["node"], "tokyo")
        state = self.rows("/targets")[0]["nodes"]["tokyo"]
        self.assertNotIn(state, ("", "ok"))

    def test_the_answer_to_a_start_gets_lost(self):
        """The task runs once, and /sessions shows it, as the error says."""
        wire = self.stub(behind=self.tokyo)
        self.mac.nodes(self.node("tokyo", wire))
        text = "lost " + uuid.uuid4().hex

        def lose(request):
            wire.forward(request)
            return CUT

        wire.script["/start"] = [lose]
        body = {"target": "tokyo/cli:echo", "text": text}
        status, payload = self.mac.call("POST", "/start", body)
        self.assertEqual((status, payload.get("error")), (504, "no answer from node"))

        def found():
            return [r for r in self.rows()[1] if r["result"] == "answer to " + text]

        until(found)
        self.assertEqual([row["node"] for row in found()], ["tokyo"])
        self.assertEqual(wire.paths().count("/start"), 1)

    def test_the_node_restarts_during_a_wait(self):
        self.addCleanup(self.restart, self.tokyo)
        wire = self.stub(behind=self.tokyo)
        self.mac.nodes(self.node("tokyo", wire))
        sid = self.start("tokyo/cli:gate", self.gate()[0], run="restart")
        waits = []

        def asked(count):
            """The node was asked so often, or one of them has given up."""
            return len(wire.seen) >= count or not all(w.is_alive() for w in waits)

        for func in (lambda: self.ask(WAIT, sid), lambda: self.wait_run("restart")):
            before = len(wire.seen)
            waits.append(Later(func))
            until(lambda: asked(before + 1))
        self.tokyo.stop(signal.SIGKILL)
        before = len(wire.seen)
        until(lambda: asked(before + 2))
        self.tokyo.start()
        status, payload = waits[0].answer()
        self.assertEqual((status, payload.get("activity")), (200, "failed"), payload)
        self.assertEqual((payload["sid"], payload["timed_out"]), (sid, False))
        timed_out, rows = waits[1].answer()
        self.assertEqual((timed_out, rows[sid]["activity"]), (False, "failed"))
        self.assertEqual(self.result(sid), "FAIL paihuo restarted")

    def test_the_mac_restarts(self):
        sid = self.start("tokyo/acp:echo", "before", run="survives")
        self.wait(sid)
        self.restart(self.mac)
        row = self.row(sid)
        self.assertEqual((row["mine"], row.get("run")), (True, "survives"))
        self.assertEqual(row["activity"], "waiting_for_input")
        self.assertEqual(self.ask(SEND, sid, "after")[0], 200)
        timed_out, rows = self.wait_run("survives")
        found = (timed_out, rows[sid]["activity"])
        self.assertEqual(found, (False, "waiting_for_input"))
        self.assertEqual(self.shown(sid), "after")

    def test_a_node_that_is_no_longer_configured(self):
        sid = self.start("tokyo/cli:echo", run="orphans")
        own = self.start("cli:echo", run="orphans")
        self.assertEqual([self.wait(sid), self.wait(own)], ["done", "done"])
        stub = self.stub()
        for nodes in ([], [self.node("box", stub)]):
            self.mac.nodes(*nodes)
            gone = 410, {"error": "node is gone"}
            for route in ROUTES:
                self.assertEqual(self.ask(route, sid), gone, route)
            for name in ("wait", "show"):
                self.assertEqual(self.tool(name, sid=sid), (True, gone[1]), name)
            rows = [row["sid"] for row in self.rows()[1]]
            self.assertEqual((own in rows, sid in rows), (True, False))
            # The other sessions of the run can still be waited for.
            timed_out, rows = self.wait_run("orphans", 1)
            self.assertEqual((timed_out, list(rows)), (True, [sid, own]))
            row = {key: rows[sid].get(key) for key in ("activity", "error")}
            self.assertEqual(row, {"activity": None, "error": "node is gone"})
            self.assertEqual(rows[own]["activity"], "done")
        self.mac.nodes(self.node("tokyo", self.tokyo))
        self.assertTrue(self.row(sid)["mine"])
        self.assertEqual(self.result(sid), "answer to hello")

    def test_old_sessions_are_forgotten_here_only(self):
        self.addCleanup(self.restart, self.mac)
        stub = self.stub()
        self.mac.nodes(self.node("tokyo", self.tokyo), self.node("box", stub))
        old = self.start("tokyo/cli:echo", run="old")
        mixed = [self.start(name, run="mixed") for name in ("tokyo/cli:echo",) * 2]
        orphan = self.start("box/cli:stub", run="orphan")
        for sid in [old] + mixed:
            self.wait(sid)
        self.mac.nodes(self.node("tokyo", self.tokyo))
        self.mac.stop()
        text = self.mac.read("registry.json")
        data = json.loads(text)
        aged = (old, mixed[0], orphan)
        at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 5 * 86400))
        for sid in aged:
            data["sessions"][sid]["at"] = at
        self.mac.write("registry.json", json.dumps(data))
        self.mac.start(PAIHUO_KEEP_DAYS="3")
        for run in ("old", "orphan"):
            self.assertEqual(self.mac.call("GET", "/wait?timeout=1&run=" + run)[0], 404)
        kept = self.mac.read("registry.json")  # Not earlier: another version may say that it is up while it still removes them.
        self.assertEqual([sid for sid in aged if sid in kept], [])
        self.assertIn(mixed[1], kept)
        self.assertEqual(list(self.wait_run("mixed")[1]), [mixed[1]])
        row = self.row(old)
        self.assertEqual((row["mine"], row.get("run")), (False, None))
        self.assertTrue(self.row(mixed[1])["mine"])
        self.assertEqual(self.result(old), "answer to hello")
        # Without PAIHUO_KEEP_DAYS nothing goes away.
        self.mac.stop()
        self.mac.write("registry.json", json.dumps(data))
        self.mac.start()
        self.assertEqual(list(self.wait_run("old")[1]), [old])


@unittest.skipUnless(shutil.which("openssl"), "needs openssl to make a certificate")
class TlsTest(StubCase):
    """The certificate is for localhost, new in each run."""

    def test_the_certificate_is_checked(self):
        folder = tempfile.mkdtemp(prefix="paihuo-tls-")
        self.addCleanup(shutil.rmtree, folder)
        config, key, cert = (os.path.join(folder, n) for n in ("config", "key", "cert"))
        with open(config, "w", encoding="utf-8") as fh:
            fh.write(OPENSSL_CONFIG)
        command = ["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes"]
        command += ["-days", "2", "-config", config, "-keyout", key, "-out", cert]
        subprocess.run(command, check=True, capture_output=True, timeout=LIMIT)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        stub = self.stub()
        stub.httpd.socket = tls.wrap_socket(stub.httpd.socket, server_side=True)
        entry = self.node("box", stub)
        hosts = ("localhost", "127.0.0.1")
        urls = ["https://%s:%d" % (host, stub.port) for host in hosts]
        for url in urls:
            self.mac.nodes(dict(entry, url=url))
            answer = self.mac.call("POST", "/start", START)
            self.assertFails(answer, 502, "node unreachable")
            self.assertRegex(answer[1]["stderr"], "(?i)certificate")
        self.assertEqual(stub.seen, [])
        if "LibreSSL" in ssl.OPENSSL_VERSION:
            return  # It cannot be told to trust this certificate.
        self.mac.stop()
        self.mac.start(SSL_CERT_FILE=cert)
        answer = self.mac.call("POST", "/start", START)
        self.assertFails(answer, 502, "node unreachable")  # It is for another name.
        self.mac.nodes(dict(entry, url=urls[0]))
        self.assertEqual(self.wait(self.start("box/cli:stub")), "done")


class WithoutNodesTest(unittest.TestCase):
    """The answers of a paihuo without nodes, byte for byte."""

    def setUp(self):
        self.mac = Machine("alone")
        self.addCleanup(self.mac.close)
        self.mac.start()

    def check(self, method, target, expected, status=200, body=None):
        headers = {"Authorization": "Bearer " + self.mac.key}
        data = None if body is None else json.dumps(body)
        answer = self.mac.raw(method, target, data, headers)
        text = answer[1].decode("utf-8")
        text = re.sub(r'(duration_sec\\?": )[0-9.]+', r"\g<1>1.5", text)
        text = re.sub(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", "TIME", text)
        self.assertEqual((answer[0], text), (status, json.dumps(expected)), target)

    @staticmethod
    def listed(**rows):
        out = {"exit_code": 0, "stdout": json.dumps(rows), "stderr": ""}
        return dict(out, island="missing")

    def test_the_file_is_created_like_the_others(self):
        self.assertTrue(os.path.exists(self.mac.path("nodes.json")), "no nodes.json")
        self.assertEqual(json.loads(self.mac.read("nodes.json")), [])
        mode = stat.S_IMODE(os.stat(self.mac.path("nodes.json")).st_mode)
        self.assertEqual(mode, 0o600)

    def test_the_answers_are_the_same_as_before(self):
        targets = [
            {"id": kind + ":" + name, "label": name, "agent": kind, "agentKey": kind}
            for kind, names in (
                ("acp", ("echo", "long", "env")),
                ("cli", ("echo", "cwd", "fail", "gate", "env")),
            )
            for name in names
        ]
        targets = [dict(row, folder=None, tier="standard") for row in targets]
        self.check("GET", "/targets", self.listed(folders=[], targets=targets))
        for path in ("/sessions", "/pending"):
            self.check("GET", path, self.listed(sessions=[]))

        headers = {"Authorization": "Bearer " + self.mac.key}
        body = {"target": "cli:echo", "text": "hello", "run": "r", "model": "m"}
        raw = self.mac.raw("POST", "/start", json.dumps(body), headers)[1]
        raw = raw.decode("utf-8")
        sid = json.loads(raw)["sid"]
        out = {"exit_code": 0, "stdout": json.dumps({"sid": sid}), "stderr": ""}
        started = dict(out, sid=sid, run="r", ignored=["model"])
        self.assertEqual(raw, json.dumps(started))

        numbers = {"duration_sec": 1.5, "process_exit_code": 0}
        done = {"sid": sid, "activity": "done"}
        waited = dict(done, timed_out=False, **numbers)
        self.check("GET", "/wait?timeout=60&sid=" + sid, waited)
        waited = {"run": "r", "sessions": [dict(done, **numbers)], "timed_out": False}
        self.check("GET", "/wait?timeout=60&run=r", waited)
        text = "working\nanswer to hello\n"
        shown = {"sid": sid, "markdown": text}
        shown["items"] = [{"text": line} for line in text.splitlines()]
        out = {"exit_code": 0, "stdout": json.dumps(shown), "stderr": ""}
        self.check("GET", "/show?sid=" + sid, dict(out, **numbers))
        found = {"exit_code": 0, "found": True, "result": "answer to hello"}
        found = dict(found, stderr="", **numbers)
        self.check("GET", "/show?extract=result&sid=" + sid, found)
        row = {"sid": sid, "agent": "cli:echo", "activity": "done", "attention": ""}
        row.update(project="workspace", preview={"user": text}, createdAt="TIME")
        row.update(mine=True, kind="cli", target="cli:echo", result="answer to hello")
        self.check("GET", "/sessions", self.listed(sessions=[dict(row, **numbers)]))

        path = os.path.join(self.mac.home, ".vibe-island/bin/island")
        reason = "[Errno 2] No such file or directory: '%s'" % path
        no_island = {"exit_code": 127, "stdout": "", "stderr": reason}
        none = dict.fromkeys(numbers)
        failed = {"error": "sessions failed", "stderr": reason}
        body = {"target": "tokyo/cli:echo", "text": "x", "sid": "tokyo/cli-1"}
        for path in ("/start", "/send", "/stop", "/archive", "/resume", "/restart"):
            self.check("POST", path, no_island, body=body)
        sid = quote(body["sid"], safe="")
        self.check("GET", "/show?sid=" + sid, dict(no_island, **none))
        self.check("GET", "/wait?timeout=1&sid=" + sid, failed, 502)
        self.check("GET", "/wait?run=none", {"error": "run not found"}, 404)

        # Nor does it matter whether the file is there.
        if os.path.exists(self.mac.path("nodes.json")):
            os.unlink(self.mac.path("nodes.json"))
        self.check("GET", "/targets", self.listed(folders=[], targets=targets))


class PauseRemoteStartTest(NodeCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: self.mac.call("POST", "/unpause", {}))

    def test_paused_remote_start_validates_locally_before_dispatch_paused(self):
        status, _ = self.mac.call("POST", "/pause", {})
        self.assertEqual(status, 200)

        status, body = self.mac.call(
            "POST",
            "/start",
            {"target": "tokyo/cli:echo", "text": "ok", "model": 123},
        )
        self.assertEqual(status, 400)
        self.assertEqual(body.get("error"), "model must be a string")

        status, body = self.mac.call("POST", "/start", {"target": "tokyo/cli:echo"})
        self.assertEqual(status, 400)
        self.assertEqual(body.get("error"), "text required")

        status, body = self.mac.call(
            "POST",
            "/start",
            {"target": "tokyo/cli:echo", "text": "blocked"},
        )
        self.assertEqual(status, 503)
        self.assertEqual(body.get("code"), "dispatch_paused")


if __name__ == "__main__":
    unittest.main()
