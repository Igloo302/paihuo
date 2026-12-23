"""Nodes: what cannot be seen through HTTP. For the rest see test_nodes.py."""

import contextlib
import io
import json
import os
import re
import socket
import time
import unittest
from unittest import mock

from tests.harness import ServerCase

KEY = 'k"ey-\\3f9a51c07be2'
OLD = "2020-01-01T00:00:00Z"
URL = "http://127.0.0.1:9/"
INVALID = "invalid answer from node"


class NodeCase(ServerCase):
    def nodes(self, *rows):
        with open(self.mod.NODES_PATH, "w") as fh:
            json.dump(rows, fh)

    def key_file(self, key=KEY):
        path = os.path.join(self.dir, "box.key")
        with open(path, "w") as fh:
            fh.write(key + "\n")
        return path

    def node(self, **fields):
        self.nodes(dict({"name": "box", "url": URL, "token_file": "box.key"}, **fields))
        [node] = self.mod.load_nodes()
        return node


class ConfigTest(NodeCase):
    def names(self, *rows):
        self.nodes(*rows)
        return [node["name"] for node in self.mod.load_nodes()]

    def test_the_file_is_created_empty_and_private(self):
        self.assertEqual(self.mod.load_nodes(), [])
        with open(self.mod.NODES_PATH) as fh:
            self.assertEqual(fh.read(), "[]\n")
        self.assertEqual(os.stat(self.mod.NODES_PATH).st_mode & 0o777, 0o600)

    def test_bad_entries_are_skipped(self):
        good = {"name": "good", "url": URL, "token_env": "A"}
        bad = ["text", {"url": URL, "token_env": "A"}, {"name": "x", "url": URL}]
        names = ["", " x", "-x", "a b", "a/b", "a.b", "a\n", "\u4e1c\u4eac", "x" * 33, 5]
        bad += [dict(good, name=name) for name in names]
        for fields in (
            {"url": "ftp://box/"},
            {"url": "http://box/?a=b"},
            {"url": "http://me:pw@box/"},
            {"token_file": "b"},
            {"token_env": ""},
            {"token_env": 5},
            {"allow_http": "yes"},
        ):
            bad.append(dict(good, name="bad", **fields))
        self.assertEqual(self.names(*(bad + [good])), ["good"])

    def test_the_first_usable_entry_of_a_name_counts(self):
        row = {"name": "A-1_b", "url": URL, "token_env": "A"}
        long = dict(row, name="b" * 32)
        rows = [dict(row, url="x"), row, dict(row, token_env="B"), long]
        self.assertEqual(self.names(*rows), ["A-1_b", long["name"]])
        self.assertEqual(self.mod.load_nodes()[0]["token_env"], "A")

    def test_a_key_in_the_config_is_refused_once_and_not_shown(self):
        row = {"name": "one", "url": URL, "token_env": "A"}
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.names(dict(row, key=KEY)), [])
            self.assertEqual(self.names(dict(row, name="two", token=KEY)), [])
            self.mod.load_nodes()
        said = err.getvalue()
        self.assertEqual([said.count("node 'one'"), said.count("node 'two'")], [1, 1])
        self.assertNotIn("3f9a51c07be2", said)

    def test_what_paihuo_starts_does_not_get_the_key(self):
        self.nodes({"name": "a", "token_env": "BOX_KEY"}, {"token_env": ["x"]}, 5)
        with mock.patch.dict(os.environ, {"BOX_KEY": KEY, "OTHER": "x"}):
            env = self.mod.child_env()
            self.assertEqual((env.get("BOX_KEY"), env["OTHER"]), (None, "x"))
            self.nodes()  # The variable is still set.
            self.assertFalse("BOX_KEY" in self.mod.child_env())

    def test_the_name_is_noted_when_the_file_is_read(self):
        """The entry may be gone when paihuo starts its first command."""
        for name, path, load in (
            ("NODE_KEY", self.mod.NODES_PATH, self.mod.load_nodes),
            ("AGENT_KEY", self.mod.A2A_TARGETS_PATH, self.mod.load_a2a_targets),
        ):
            for text in ("[]", "[{"):
                self.mod.TOKEN_ENV_NAMES.clear()
                with open(path, "w") as fh:
                    json.dump([{"name": "a", "url": URL, "token_env": name}], fh)
                self.assertEqual(len(load()), 1)
                with open(path, "w") as fh:
                    fh.write(text)
                with mock.patch.dict(os.environ, {name: KEY}):
                    # Not assertNotIn(): it would print the environment.
                    self.assertFalse(name in self.mod.child_env(), name)

    def test_many_ask_for_a_file_that_was_deleted(self):
        self.mod.load_nodes()
        for _ in range(20):
            os.unlink(self.mod.NODES_PATH)
            self.assertEqual(self.together(12, self.mod.load_nodes), [[]] * 12)

    def test_a_file_that_appears_in_the_meantime_is_kept(self):
        self.node()
        with mock.patch.object(os.path, "exists", return_value=False):
            self.mod.ensure_targets_file(self.mod.NODES_PATH)
        self.assertEqual(len(self.mod.load_nodes()), 1)

    def test_when_the_key_may_leave_this_machine(self):
        own, box = self.mod.API_KEY, "http://box.example/"
        for key, url, fields, fine in (
            (own, URL, {}, True),
            (own, "https://box.example/", {}, False),
            (KEY, "https://box.example/", {}, True),
            (KEY, box, {}, False),
            (KEY, box, {"allow_http": True}, True),
        ):
            self.key_file(key)
            node = self.node(url=url, **fields)
            if fine:
                self.assertEqual(self.mod.remote_token(node), key)
                continue
            with mock.patch.object(self.mod, "remote_connect") as connect:
                with self.assertRaises(self.mod.NodeError) as caught:
                    self.mod.ask_node(node, "GET", "/targets", 5)
            connect.assert_not_called()
            self.assertEqual(caught.exception.payload["error"], "node unreachable")
            self.assertNotIn(key, caught.exception.in_words())


class AnswerTest(NodeCase):
    def test_the_key_is_removed_however_it_is_written(self):
        inner = json.dumps({"sid": "cli-1", KEY: [KEY]}).replace("9a51", "\\u0039a51")
        answer = {"stdout": inner, "stderr": "Bearer " + KEY, "more": [{"a": KEY}]}
        clean = self.mod.without_key(answer, KEY)
        said = json.loads(clean["stdout"])
        self.assertEqual(said, {"sid": "cli-1", "[token]": ["[token]"]})
        self.assertEqual(clean["stderr"], "Bearer [token]")
        self.assertEqual(clean["more"], [{"a": "[token]"}])

    def test_an_answer_without_the_key_stays_as_it_is(self):
        answer = {"exit_code": 0, "stdout": '{"b":1,  "a": "\\u00e9"}', "result": None}
        self.assertEqual(self.mod.without_key(answer, KEY), answer)

    def test_the_key_is_removed_from_what_paihuo_cannot_read(self):
        """Another reader may be able to: of long numbers, or of deep lists."""
        hidden = "".join("\\u%04X" % ord(char) for char in "a/key-3f9a51")
        for rest in ("9" * 4100, "[" * 5000 + "]" * 5000, "", "1"):
            for shape in (hidden, "a\\/key-3f9a51"):
                text = '{"a": "%s", "n": %s}' % (shape, rest)
                for field in ("stdout", "stderr"):
                    answer = {field: text}
                    clean = self.mod.without_key(answer, "a/key-3f9a51")[field]
                    self.assertTrue(clean.startswith('{"a": "[token]", "n": ' + rest))

    def test_a_status_that_no_paihuo_gives(self):
        """Passed on, it would be an answer without a body, or a false success."""
        for status in (101, 103, 201, 202, 204, 206, 299, 301, 399, 600, 999):
            with self.assertRaises(self.mod.RemoteError, msg=status) as caught:
                self.mod.read_answer(status, b'{"sid": "cli-1"}', KEY)
            self.assertIn("HTTP %d" % status, str(caught.exception))
        for status in (200, 400, 404, 429, 500, 504, 599):
            answer = self.mod.read_answer(status, b'{"sid": "cli-1"}', KEY)
            self.assertEqual(answer, {"sid": "cli-1"})

    def test_a_number_that_strict_readers_refuse(self):
        for number in ("NaN", "Infinity", "-Infinity", "1e999", "-1e999"):
            raw = '{"sessions": [{"sid": "a", "n": [%s]}]}' % number
            with self.assertRaises(self.mod.RemoteError):
                self.mod.read_answer(200, raw.encode("ascii"), KEY)
            self.key_file()
            answer = 200, {"exit_code": 0, "stdout": raw}
            with mock.patch.object(self.mod, "ask_node", return_value=answer):
                with self.assertRaises(self.mod.NodeError) as caught:
                    self.mod.node_rows(self.node(), "/sessions")
            self.assertEqual(caught.exception.payload["error"], INVALID)

    def test_a_text_that_is_nested_too_deeply_breaks_nothing(self):
        """Whether Python can read or write it depends on where it is asked to."""
        node = self.node()
        rows = '{"sid": "cli-1", "sessions": [{"sid": "a", "x": %s}]}'
        for depth in list(range(200, 1100, 20)) + [5000, 50000]:
            stdout = rows % ("[" * depth + "]" * depth)
            raw = json.dumps({"exit_code": 0, "stdout": stdout}).encode("ascii")
            answer = 200, self.mod.read_answer(200, raw, KEY)
            shown = self.mod.pass_on(node, *answer)
            self.mod._mcp_tool_result(*shown, unwrap_stdout=True)
            with mock.patch.object(self.mod, "ask_node", return_value=answer):
                with self.assertRaises(self.mod.NodeError, msg=depth):
                    self.mod.node_rows(node, "/sessions")

    def test_an_answer_of_very_many_values_is_refused(self):
        many = "{}," * 1000000 + "{}"
        row = {"sid": "cli-0123", "activity": "done", "result": "fine, thanks"}
        row = dict(row, preview={"user": "one, two"}, mine=True, kind="cli", project="")
        row.update(agent="cli:x", target="cli:x", attention="", duration_sec=1.5)
        row.update(process_exit_code=0, createdAt="2026-01-02T03:04:05Z")
        stdout = json.dumps({"sessions": [row] * 12000})
        fine = json.dumps({"exit_code": 0, "stdout": stdout})
        self.assertLess(len(fine), self.mod.REMOTE_ANSWER_MAX)
        answer = self.mod.read_answer(200, fine.encode("ascii"), KEY)
        self.assertEqual(answer["stdout"], stdout)
        for text in (
            '{"a": [%s]}' % many,
            json.dumps({"stdout": "[%s]" % many}),
            json.dumps({"stdout": "[%s]" % many}).replace(",", "\\u002c"),
        ):
            with self.assertRaises(self.mod.RemoteError):
                self.mod.read_answer(200, text.encode("ascii"), KEY)

    def test_mcp_gives_a_text_that_is_not_quite_json_as_it_is(self):
        for text in ('{"n": %s}' % ("9" * 5000), "[" * 200000 + "]" * 200000, "x", "5"):
            payload = {"exit_code": 0, "stdout": text, "stderr": ""}
            result = self.mod._mcp_tool_result(200, payload, unwrap_stdout=True)
            self.assertEqual(json.loads(result["content"][0]["text"]), payload)

    def test_a_long_page_still_fits_with_the_longer_sid(self):
        items = [{"text": "x"}] * 1000
        node = {"name": "n" * 32}
        page = self.mod.fit_show_json({"sid": "cli-1", "markdown": "", "items": items})
        self.assertGreater(len(page), self.mod.MAX_CHARS - 34)
        _status, payload = self.mod.pass_on(node, 200, {"stdout": page})
        self.assertLessEqual(len(payload["stdout"]), self.mod.MAX_CHARS)
        self.assertEqual(json.loads(payload["stdout"])["sid"], node["name"] + "/cli-1")

    def test_an_answer_that_is_nested_too_deeply(self):
        raw = b'{"a": ' * 5000 + b"1" + b"}" * 5000
        with self.assertRaises(self.mod.RemoteError):
            self.mod.read_answer(200, raw, KEY)

    def test_the_words_for_a_failure_are_short(self):
        node = self.node()
        error = self.mod.NodeError(502, "node unreachable", node, "a\nb " * 500)
        self.assertTrue(error.in_words().startswith("node unreachable: a b a b"))
        self.assertLessEqual(len(error.in_words()), 300)


class Clock(object):
    """Stands in for the time module, so that a long wait takes no time."""

    def __init__(self):
        self.now = 1000.0

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class WaitTest(NodeCase):
    def ask(self, timeout, answer, node_name="cli-1"):
        """Run node_waits() on a fake clock.

        Returns ([(when, seconds, limit) of each question], results, time taken).
        """
        clock, asked = Clock(), []

        def ask_node(_node, method, path, limit, connect):
            self.assertLessEqual(connect, min(limit, max(1, 1000 + timeout - clock.now)))
            self.assertEqual(method, "GET")
            found = re.fullmatch(r"/wait\?sid=cli-1&timeout=(\d+)", path)
            seconds = int(found.group(1))
            asked.append((round(clock.now - 1000), seconds, round(limit)))
            return answer(clock, seconds)

        node = self.node()
        with mock.patch.object(self.mod, "time", clock):
            with mock.patch.object(self.mod, "ask_node", ask_node):
                found = list(self.mod.node_waits(node, node_name, 1000 + timeout))
        return asked, found, clock.now - 1000

    @staticmethod
    def still_running(clock, seconds):
        clock.now += seconds
        return 200, {"sid": "cli-1", "activity": "processing", "timed_out": True}

    def test_one_question_waits_25_seconds_at_most(self):
        asked, found, took = self.ask(60, self.still_running)
        self.assertEqual(asked, [(0, 25, 35), (25, 25, 35), (50, 10, 13)])
        self.assertEqual([again for _status, _payload, again in found], [True] * 3)
        self.assertEqual(took, 60)

    def test_a_node_that_answers_too_early_is_not_asked_all_the_time(self):
        def at_once(_clock, _seconds):
            return 200, {"activity": "processing", "timed_out": True}

        asked, _found, took = self.ask(5, at_once)
        self.assertEqual([when for when, _seconds, _limit in asked], [0, 1, 2, 3, 4])
        self.assertLessEqual(took, 5)

    def test_a_node_that_is_down_is_asked_until_the_time_is_up(self):
        def down(_clock, _seconds):
            raise self.mod.NodeError(502, "node unreachable", again=True)

        asked, found, took = self.ask(3, down)
        self.assertEqual([when for when, _seconds, _limit in asked], [0, 1, 2])
        self.assertEqual(found[-1], (502, {"error": "node unreachable"}, True))
        self.assertEqual(took, 3)

    def test_the_last_answer_counts_if_the_node_is_slow_at_the_end(self):
        def slow(clock, seconds):
            if seconds == 25:
                return self.still_running(clock, seconds)
            clock.now += seconds + 3
            raise self.mod.NodeError(504, "no answer from node", again=True)

        _asked, found, _took = self.ask(30, slow)
        states = [(status, said.get("activity")) for status, said, _again in found]
        self.assertEqual(states, [(200, "processing")] * 2)
        self.assertTrue(found[-1][1]["timed_out"])
        _asked, found, _took = self.ask(5, slow)  # It has said nothing yet.
        self.assertEqual([status for status, _said, _again in found], [504])

    def test_all_addresses_of_a_name_share_the_time(self):
        """A machine that is off, with an IPv4 and an IPv6 address."""
        self.key_file()
        self.node(url="http://box.example/", allow_http=True)
        place = socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.1", 80)

        def silent(sock, _place):
            time.sleep(sock.gettimeout())
            raise socket.timeout("timed out")

        began = time.monotonic()
        with mock.patch.object(socket, "getaddrinfo", return_value=[place, place]):
            with mock.patch.object(socket.socket, "connect", silent):
                status, payload = self.mod.exec_wait_sid("box/cli-1", 1)
        self.assertEqual((status, payload["error"]), (502, "node unreachable"))
        self.assertLess(time.monotonic() - began, 3.5)

    def two_sessions(self, script):
        """The run r with a session of Island, which is this script, and one of box."""
        self.fake_island(script)
        self.key_file()
        self.node()
        self.mod.record_dispatch("isl-000001", "claude", "r")
        self.mod.record_dispatch("box/cli-1", "box/x", "r", {"node": "box"})
        done = 200, {"sid": "cli-1", "activity": "done", "timed_out": False}
        return mock.patch.object(self.mod, "ask_node", return_value=done)

    def test_no_node_is_asked_if_island_refuses(self):
        with self.two_sessions("sys.exit(1)\n") as ask_node:
            status, payload = self.mod.exec_wait_run("r", 5)
        self.assertEqual((status, payload["error"]), (502, "sessions failed"))
        ask_node.assert_not_called()

    def test_a_node_is_asked_even_if_island_takes_all_of_the_time(self):
        row = {"sid": "isl-000001", "activity": "processing"}
        script = "import time\ntime.sleep(1.3)\nprint(json.dumps({'sessions': [%r]}))\n"
        with self.two_sessions(script % row):
            status, payload = self.mod.exec_wait_run("r", 1)
        self.assertEqual((status, payload["timed_out"]), (200, True))
        activities = [row["activity"] for row in payload["sessions"]]
        self.assertEqual(activities, ["processing", "done"])

    def follow(self, name, timeout, missing_sec):
        self.mod.WAIT_MISSING_SEC, self.mod.NODE_RETRY_SEC = missing_sec, 0.05
        self.key_file()
        self.node()
        self.mod.record_dispatch("box/" + name, "box/x", "r", {"node": "box"})
        gone = 404, {"error": "sid not found"}
        with mock.patch.object(self.mod, "ask_node", return_value=gone):
            began = time.monotonic()
            _status, payload = self.mod.exec_wait_run("r", timeout)
        return payload["sessions"][0]["activity"], time.monotonic() - began

    def test_a_session_that_the_node_does_not_know_is_missing(self):
        activity, took = self.follow("cli-1", 10, missing_sec=60)
        self.assertEqual(activity, "missing")
        self.assertLess(took, 5)

    def test_island_on_a_node_gets_time_to_list_a_new_session(self):
        activity, took = self.follow("isl-000001", 10, missing_sec=0.4)
        self.assertEqual(activity, "missing")
        self.assertGreaterEqual(took, 0.4)


class CleanupTest(NodeCase):
    def test_only_the_note_of_an_old_remote_session_is_removed(self):
        outside = os.path.join(self.dir, "keep.md")
        with open(outside, "w") as fh:
            fh.write("x")
        bad_sid = "box/../../keep"  # A sid of a node never becomes a file name.
        for sid, at in (("box/cli-1", OLD), (bad_sid, OLD), ("box/cli-2", None)):
            extra = {"node": "box"}
            if at:
                extra["at"] = at
            self.mod.record_dispatch(sid, "box/cli:x", "r", extra)
        self.mod.record_dispatch("isl-000001", "claude", "r", {"at": OLD})
        os.makedirs(os.path.join(self.mod.LOGS_DIR, "box"))
        self.mod.remove_old_sessions(30)
        data = self.mod.load_registry()
        self.assertEqual(sorted(data["sessions"]), ["box/cli-2", "isl-000001"])
        sids = [item["sid"] for item in data["runs"]["r"]]
        self.assertEqual(sids, ["box/cli-2", "isl-000001"])
        self.assertTrue(os.path.exists(outside))


if __name__ == "__main__":
    unittest.main()
