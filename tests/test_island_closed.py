"""Vibe Island is installed, but its app is not open: that is not a fault."""

import json
import os
import sys
import time
import unittest
from unittest import mock

from tests.harness import ServerCase, http_json, load_module

APP = "/Applications/Vibe Island.app/Contents/MacOS/"
OPEN = "/sbin/launchd\n%sVibe Island\n/usr/bin/ssh-agent\n" % APP
CLOSED = "/sbin/launchd\n/Applications/Notes.app/Contents/MacOS/Notes\n"
UNKNOWN = ""
LISTS = ("/targets", "/sessions", "/pending")
FAILURES = (  # What the command does, and what the lists say about it in stderr.
    ("sys.exit('no app')\n", "no app\n"),
    ("print('no app')\n", "unexpected island output: no app\n"),
    ("", ""),
)
SID = "isl-000001"
ASKS = (  # Everything that only Island can answer.
    ("POST", "/start", {"target": "claude", "text": "x"}),
    ("POST", "/send", {"sid": SID, "text": "x"}),
    ("POST", "/stop", {"sid": SID}),
    ("POST", "/archive", {"sid": SID}),
    ("POST", "/resume", {"sid": SID}),
    ("POST", "/restart", {"sid": SID}),
    ("GET", "/show?sid=" + SID),
    ("GET", "/show?extract=result&sid=" + SID),
    ("GET", "/wait?timeout=1&sid=" + SID),
    ("GET", "/wait?timeout=1&run=r"),
    ("GET", "/usage"),
    ("GET", "/earlier"),
    ("GET", "/find?q=x"),
    ("GET", "/tasks"),
    ("GET", "/inbox"),
)


class ClosedCase(ServerCase):
    def setUp(self):
        super().setUp()
        self.running(CLOSED)
        self.closed = {"island": "not_running", "hint": self.mod.ISLAND_HINT}

    def running(self, programs):
        self.mod.running_programs = lambda: programs

    def times_out(self):
        self.fake_island("")
        self.mod.run_island = lambda *_args, **_options: (124, "part", "slow", True)

    def health(self):
        self.mod.ISLAND_HEALTH = (float("-inf"), None)
        status, payload = http_json(self.port, "GET", "/health")
        self.assertEqual(status, 200)
        return payload


class ListTest(ClosedCase):
    def listed(self, route):
        """The answer without its rows, which have to have our own target or session."""
        payload, data = self.rows(route)
        if route != "/pending":
            [rows] = [data[key] for key in ("targets", "sessions") if key in data]
            names = [row.get("id") or row["sid"] for row in rows]
            self.assertIn("cli:echo" if route == "/targets" else self.sid, names)
        del payload["stdout"]
        return payload

    def test_a_command_that_fails(self):
        self.sid = self.start("cli:echo")
        for script, stderr in FAILURES:
            self.fake_island(script)
            code = 1 if "exit" in script else 0
            for route in LISTS:
                base = {"exit_code": code, "stderr": stderr}
                for programs, state in (
                    (CLOSED, self.closed),
                    (OPEN, {"island": "error"}),
                    (UNKNOWN, {"island": "error"}),
                ):
                    self.running(programs)
                    self.assertEqual(self.listed(route), dict(base, **state), route)

    def test_a_command_that_does_not_answer(self):
        self.sid = self.start("cli:echo")
        self.times_out()
        refusal = {"exit_code": 124, "stdout": "part", "stderr": "slow", "error": "timeout"}
        for route in LISTS:
            self.running(CLOSED)
            expected = dict({"exit_code": 124, "stderr": "slow"}, **self.closed)
            self.assertEqual(self.listed(route), expected, route)
            for programs in (OPEN, UNKNOWN):
                self.running(programs)
                self.assertEqual(self.call("GET", route), (504, refusal), route)

    def test_not_installed_stays_missing(self):
        for route in LISTS:
            payload = self.rows(route)[0]
            self.assertEqual((payload["island"], "hint" in payload), ("missing", False))
        self.assertEqual(self.health()["island"], "missing")
        self.assertNotIn("hint", self.health())
        for ask in ASKS:
            self.assertNotIn("hint", self.call(*ask)[1], ask)

    def test_a_node_with_a_closed_island(self):
        """Its answers go through; they say nothing about this machine."""
        with open(self.mod.NODES_PATH, "w") as fh:
            entry = {"name": "tokyo", "url": "http://127.0.0.1:1", "token_file": "none"}
            json.dump([entry], fh)
        said = {
            "exit_code": 1,
            "stdout": json.dumps({"targets": [{"id": "cli:x"}]}),
            "stderr": "no app",
            "island": "not_running",
            "hint": "open it",
        }
        self.mod.ask_node = lambda *_args, **_options: (200, said)
        self.fake_island("print(json.dumps({'targets': [{'id': 'claude'}]}))\n")
        payload, data = self.rows("/targets")
        names = [row["id"] for row in data["targets"]]
        self.assertLessEqual({"claude", "tokyo/cli:x"}, set(names))
        self.assertEqual(payload["nodes"], {"tokyo": "ok"})
        self.assertNotIn("island", payload)
        self.assertNotIn("hint", payload)
        self.assertEqual((self.health()["island"], self.health()["targets"]["nodes"]), ("ok", 1))
        body = {"target": "tokyo/claude", "text": "x"}
        self.assertEqual(self.call("POST", "/start", body), (200, dict(said, node="tokyo")))
        # And the other way round.
        self.fake_island("sys.exit('no app')\n")
        payload = self.rows("/targets")[0]
        self.assertEqual((payload["island"], payload["hint"]), tuple(self.closed.values()))
        self.assertEqual(payload["nodes"], {"tokyo": "ok"})


class HealthTest(ClosedCase):
    def test_only_the_state_and_the_hint_are_new(self):
        self.fake_island("sys.stderr.write('secret /path')\nsys.exit(7)\n")
        self.running(OPEN)
        error = self.health()
        self.assertEqual(error["island"], "error")
        self.running(UNKNOWN)
        self.assertEqual(self.health(), error)
        self.running(CLOSED)
        self.assertEqual(self.health(), dict(error, **self.closed))
        for script, _stderr in FAILURES:
            self.fake_island(script)
            self.assertEqual(self.health(), dict(error, **self.closed), script)

    def test_a_command_that_does_not_answer(self):
        self.mod.HEALTH_ISLAND_SEC = 0.3
        self.fake_island("import time\ntime.sleep(20)\n")
        payload = self.health()
        self.assertEqual((payload["island"], payload["hint"]), tuple(self.closed.values()))
        self.running(OPEN)
        self.assertEqual(self.health()["island"], "error")

    def test_the_command_decides_and_not_the_list_of_programs(self):
        """Perhaps Island can start its app by itself."""
        self.mod.running_programs = lambda: self.fail("nobody has to know")
        self.fake_island(
            "rows = {'targets': [{'id': 'claude'}], 'sessions': []}\n"
            "print(json.dumps(rows))\n"
        )
        self.assertEqual((self.health()["island"], self.health()["targets"]["island"]), ("ok", 1))
        for route in LISTS:
            self.assertNotIn("island", self.rows(route)[0])
        self.assertEqual(self.call("GET", "/usage")[1]["exit_code"], 0)

    def test_an_app_that_was_opened_is_soon_seen(self):
        """Without asking Island more often than after an error."""
        looks, asks = [], []
        self.fake_island("")
        self.mod.running_programs = lambda: looks.append(1) or self.programs
        self.mod.ask_island_health = lambda: asks.append(1) or ("ok", 2)

        def health(state, age=0, looked=60):
            """(state, how often it looked, how often it asked), so long after the last time."""
            del looks[:], asks[:]
            now = time.monotonic()
            self.mod.ISLAND_HEALTH = (now - age, (state, None))
            self.mod.ISLAND_LOOKED = now - looked
            return self.mod.island_health()[0], len(looks), len(asks)

        self.programs = CLOSED
        self.assertEqual(health("not_running"), ("not_running", 1, 0))
        self.assertEqual(health("not_running", self.mod.HEALTH_CACHE_SEC), ("ok", 0, 1))
        for self.programs in (OPEN, UNKNOWN):
            self.assertEqual(health("not_running"), ("ok", 1, 1))
            self.assertEqual(health("not_running", looked=0), ("not_running", 0, 0))
            self.assertEqual(health("error"), ("error", 0, 0))
            self.assertEqual(health("ok"), ("ok", 0, 0))

    def test_an_app_that_was_just_opened_may_need_a_moment(self):
        """Its command fails at first; such an error is soon asked about again."""
        self.fake_island("")
        clock, asks = [1000.0], []
        self.mod.time = mock.Mock(wraps=time, monotonic=lambda: clock[0])
        self.mod.ask_island_health = lambda: asks.append(1) or (self.state, None)

        def health(seconds):
            """What /health says in each of these seconds, and how often it asks Island."""
            del asks[:]
            said = set()
            for _ in range(seconds):
                clock[0] += 1
                said.add(self.mod.island_health()[0])
            return said, len(asks)

        for closed_for in (5, self.mod.HEALTH_CACHE_SEC):  # Opened before or after the next question.
            self.mod.ISLAND_HEALTH = (float("-inf"), None)
            self.running(CLOSED)
            self.state = "not_running"
            self.assertEqual(health(1), ({"not_running"}, 1))
            clock[0] += closed_for
            self.running(OPEN)
            self.state = "error"
            self.assertEqual(health(4), ({"error"}, 2))
            self.state = "ok"
            self.assertEqual(health(2), ({"ok"}, 1))
        # Not for ever: 30 seconds after it was opened, it is an error like any other.
        self.state = "not_running"
        health(self.mod.HEALTH_CACHE_SEC)
        self.state = "error"
        health(self.mod.HEALTH_CACHE_SEC + 2)
        self.assertEqual(health(self.mod.HEALTH_CACHE_SEC), ({"error"}, 1))

    def test_many_callers_do_not_start_a_process_each(self):
        looks = []
        self.mod.running_programs = lambda: looks.append(1) or CLOSED
        self.mod.HEALTH_LOOK_SEC = 60  # This computer may be busy.
        self.fake_island("sys.exit(1)\n")
        self.health()
        for _ in range(10):
            http_json(self.port, "GET", "/health")
        self.assertEqual(len(looks), 2)  # After the command, and once more.


class AnswerTest(ClosedCase):
    def answers(self, programs):
        self.running(programs)
        self.mod.record_dispatch(SID, "claude", "r")
        return [self.call(*ask) for ask in ASKS]

    def test_the_answer_of_the_command_with_two_more_fields(self):
        self.fake_island("print('half')\nsys.exit('no app')\n")
        for case in ("fails", "times out"):
            if case == "times out":
                self.times_out()
            before = self.answers(UNKNOWN)
            self.assertEqual(self.answers(OPEN), before)
            for ask, old, new in zip(ASKS, before, self.answers(CLOSED)):
                self.assertNotIn("island", old[1], ask)
                self.assertNotIn("hint", old[1], ask)
                self.assertEqual(new, (old[0], dict(old[1], **self.closed)), ask)

    def test_an_answer_of_island_is_left_alone(self):
        row = {"sid": SID, "activity": "done"}
        self.fake_island("print(json.dumps({'sid': %r, 'sessions': [%r]}))\n" % (SID, row))
        for ask, (status, payload) in zip(ASKS, self.answers(CLOSED)):
            self.assertEqual(status, 200, ask)
            self.assertNotIn("hint", payload, ask)

    def test_our_own_targets_say_nothing_about_island(self):
        self.fake_island("sys.exit(1)\n")
        status, payload = self.call("POST", "/start", {"target": "cli:fail", "text": "x"})
        self.assertEqual(status, 200)
        self.wait(payload["sid"])
        for answer in (payload, self.result(payload["sid"])):
            self.assertNotIn("hint", answer)


class McpTest(ClosedCase):
    def tool(self, name, **arguments):
        params = {"name": name, "arguments": arguments}
        body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": params}
        result = self.call("POST", "/mcp", body)[1]["result"]
        return result["isError"], json.loads(result["content"][0]["text"])

    def test_the_tools_say_the_same_as_the_routes(self):
        for prepare in (lambda: self.fake_island("sys.exit('no app')\n"), self.times_out):
            prepare()
            for name in ("targets", "sessions", "pending", "health"):
                self.mod.ISLAND_HEALTH = (float("-inf"), None)
                failed, payload = self.tool(name)
                self.assertFalse(failed, (name, payload))
                state = {key: payload[key] for key in ("island", "hint")}
                self.assertEqual(state, self.closed, name)
            failed, payload = self.tool("start", target="claude", text="x")
            self.assertEqual((failed, payload["hint"]), (True, self.mod.ISLAND_HINT))

    def test_the_state_is_in_the_description(self):
        [tool] = [tool for tool in self.mod.MCP_TOOLS if tool["name"] == "health"]
        self.assertIn("not_running", tool["description"])


class ProgramsTest(ServerCase):
    def setUp(self):
        self.addCleanup(mock.patch.stopall)
        super().setUp()
        self.mod = load_module(self.dir)  # The harness has replaced a function in it.
        self.programs = self.mod.running_programs
        self.mod.PS_SEC = 20  # This computer may be busy.
        self.fake_island("")

    def state(self, programs):
        self.mod.running_programs = lambda: programs
        return self.mod.island_closed().get("island")

    def test_which_programs_are_the_app(self):
        for path in (
            APP + "Vibe Island",
            APP + "VibeIsland",
            "/Users/a b/Apps/Vibe Island.app/Contents/MacOS/Vibe Island",
        ):
            self.assertIsNone(self.state("/sbin/launchd\n%s\n/bin/zsh\n" % path), path)
            self.assertIsNone(self.state(path), path)
        for path in (
            APP + "island",  # The command itself, which may be a link into the app.
            "/Users/a/.vibe-island/bin/island",
            "/Applications/Vibe Island.app/Contents/Helpers/helper",
            "/Applications/My Vibe Island.app/Contents/MacOS/My Vibe Island",
            APP,
            "vim /Applications/Vibe Island.app",
        ):
            self.assertEqual(self.state("/sbin/launchd\n%s\n" % path), "not_running", path)
        self.assertIsNone(self.state(APP + "island\n" + APP + "Vibe Island\n"))
        for nothing in ("", " \n"):
            self.assertIsNone(self.state(nothing))

    def ps(self, script):
        path = os.path.join(self.dir, "ps")
        with open(path, "w") as fh:
            fh.write("#!/bin/sh\n" + script)
        os.chmod(path, 0o755)
        self.mod.PS = path

    def test_the_list_of_programs(self):
        mock.patch.object(sys, "platform", "darwin").start()
        self.ps('echo "$@"\n')
        self.assertEqual(self.programs(), "-axo comm=\n")
        self.ps("printf '/a/\\377\\n'\n")
        self.assertEqual(self.programs(), "/a/\ufffd\n")
        self.ps("echo /half\nexit 1\n")
        self.assertEqual(self.programs(), "")
        self.mod.PS_SEC = 0.2
        self.ps("echo /half\nexec sleep 20\n")
        self.assertEqual(self.programs(), "")
        self.mod.PS = os.path.join(self.dir, "no-ps")
        self.assertEqual(self.programs(), "")

    def test_only_macos_can_tell(self):
        self.ps("echo /sbin/init\n")
        mock.patch.object(sys, "platform", "linux").start()
        self.assertEqual(self.programs(), "")


if __name__ == "__main__":
    unittest.main()
