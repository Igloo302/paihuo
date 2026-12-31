"""/health answers without a key: it must say little, stay up and cost little."""

import json
import os
import signal
import threading
import time
import unittest

from tests.harness import CLI_MODES, MODES, ServerCase, http_json

ACP_COUNT = len(MODES) + 3
CLI_COUNT = len(CLI_MODES)


class HealthTest(ServerCase):
    def setUp(self):
        super().setUp()
        self.calls = os.path.join(self.dir, "island-calls")
        self.gate = os.path.join(self.dir, "gate")

    def island(self, script):
        """A fake Island that notes each call, then runs `script`."""
        self.fake_island(
            "import os, time\n"
            "with open(%r, 'a') as fh:\n"
            "    fh.write(' '.join(args) + '\\n')\n"
            "def targets(count):\n"
            "    row = {'id': 'secret-id', 'label': 'secret', 'folder': '/secret'}\n"
            "    print(json.dumps({'v': 1, 'targets': [row] * count}))\n"
            "def wait_for_gate():\n"
            "    end = time.time() + 20\n"
            "    while not os.path.exists(%r) and time.time() < end:\n"
            "        time.sleep(0.02)\n" % (self.calls, self.gate) + script
        )

    def island_calls(self):
        if not os.path.exists(self.calls):
            return []
        with open(self.calls) as fh:
            return fh.read().splitlines()

    def open_gate(self):
        with open(self.gate, "w"):
            pass

    def health(self):
        status, payload = http_json(self.port, "GET", "/health")
        self.assertEqual(status, 200, payload)
        return payload

    def expected(self, state, count, acp=ACP_COUNT, cli=CLI_COUNT, grokbot=0, gemini=1, doubao=0):
        return {
            "status": "ok",
            "version": self.mod.VERSION,
            "targets": {
                "island": count,
                "acp": acp,
                "cli": cli,
                "a2a": 0,
                "grokbot": grokbot,
                "gemini": gemini,
                "doubao": doubao,
                "plugins": 0,
                "nodes": 0,
            },
            "island": state,
            "paused": False,
        }

    def in_background(self, func):
        out = []
        thread = threading.Thread(target=lambda: out.append(func()))
        thread.start()
        self.addCleanup(thread.join)
        return thread, out

    def last_answer(self, age, count):
        """Pretend that Island listed `count` targets `age` seconds ago."""
        self.mod.ISLAND_HEALTH = (time.monotonic() - age, ("ok", count))

    def refresh_in_background(self):
        thread, out = self.in_background(self.health)
        end = time.monotonic() + 10
        while not self.island_calls() and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(len(self.island_calls()), 1)
        return thread, out

    def test_without_island_only_our_own_targets_are_counted(self):
        self.assertEqual(self.health(), self.expected("missing", None))

    def test_island_targets_are_counted_but_not_named(self):
        self.island("targets(4)\n")
        self.assertEqual(self.health(), self.expected("ok", 4))
        self.assertEqual(self.island_calls(), ["start --list"])

    def test_the_counts_are_those_of_targets(self):
        self.island("targets(2)\n")
        rows = self.rows("/targets")[1]["targets"]
        self.assertEqual(sum(self.health()["targets"].values()), len(rows))

    def test_an_island_that_fails_is_an_error_without_details(self):
        for script in (
            "sys.stderr.write('secret')\nsys.exit(7)\n",
            "targets(3)\nsys.exit(1)\n",
            "print('secret')\n",
            "print(json.dumps({'targets': ['secret']}))\n",
            "print(json.dumps(['secret']))\n",
            "print('[' * 200000)\n",
        ):
            self.mod.ISLAND_HEALTH = (float("-inf"), None)
            self.island(script)
            self.assertEqual(self.health(), self.expected("error", None), script)

    def test_an_island_that_hangs_is_an_error_after_a_short_wait(self):
        self.assertLessEqual(self.mod.HEALTH_ISLAND_SEC, 5)
        self.mod.HEALTH_ISLAND_SEC = 0.5
        self.island("wait_for_gate()\ntargets(1)\n")
        self.assertEqual(self.health(), self.expected("error", None))
        self.assertFalse(os.path.exists(self.gate))

    def test_an_island_that_hangs_leaves_no_process_behind(self):
        self.mod.HEALTH_ISLAND_SEC = 3
        pid_file = os.path.join(self.dir, "child-pid")
        # A shell, because Python may need more than a second to start under load.
        path = os.path.join(self.dir, "hanging-island")
        with open(path, "w") as fh:
            fh.write("#!/bin/sh\nsleep 30 &\necho $! > '%s'\nwait\n" % pid_file)
        os.chmod(path, 0o755)
        self.mod.ISLAND = path
        self.assertEqual(self.health(), self.expected("error", None))
        with open(pid_file) as fh:
            pid = int(fh.read())
        self.addCleanup(self.end, pid)
        deadline = time.monotonic() + 3
        while self.is_running(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertFalse(self.is_running(pid))

    @staticmethod
    def is_running(pid):
        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    @staticmethod
    def end(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def test_a_missing_targets_file_counts_as_empty_and_stays_missing(self):
        for path in (self.mod.ACP_TARGETS_PATH, self.mod.CLI_TARGETS_PATH):
            os.unlink(path)
        self.assertEqual(self.health(), self.expected("missing", None, acp=0, cli=0))
        self.assertFalse(os.path.exists(self.mod.ACP_TARGETS_PATH))
        self.assertFalse(os.path.exists(self.mod.CLI_TARGETS_PATH))

    def test_island_is_not_asked_again_for_a_while(self):
        for script, state, count in (
            ("targets(1)\n", "ok", 1),
            ("sys.exit(1)\n", "error", None),
        ):
            self.mod.ISLAND_HEALTH = (float("-inf"), None)
            before = len(self.island_calls())
            self.island(script)
            for _ in range(5):
                self.assertEqual(self.health(), self.expected(state, count))
            self.assertEqual(len(self.island_calls()), before + 1, script)

    def test_an_old_answer_is_replaced(self):
        self.island("targets(2)\n")
        self.last_answer(self.mod.HEALTH_CACHE_SEC - 10, 1)
        self.assertEqual(self.health(), self.expected("ok", 1))
        self.last_answer(self.mod.HEALTH_CACHE_SEC + 1, 1)
        self.assertEqual(self.health(), self.expected("ok", 2))

    def test_the_first_callers_share_one_answer(self):
        self.island("time.sleep(0.5)\ntargets(3)\n")
        answers = self.together(8, self.health)
        self.assertEqual(answers, [self.expected("ok", 3)] * 8)
        self.assertEqual(len(self.island_calls()), 1)

    def test_a_recent_answer_is_given_while_island_is_asked_again(self):
        self.island("wait_for_gate()\ntargets(2)\n")
        self.last_answer(self.mod.HEALTH_CACHE_SEC + 1, 1)
        thread, out = self.refresh_in_background()
        for _ in range(3):
            self.assertEqual(self.health(), self.expected("ok", 1))
        self.assertEqual(out, [])  # Island has still not answered.
        self.open_gate()
        thread.join()
        self.assertEqual(out, [self.expected("ok", 2)])
        self.assertEqual(len(self.island_calls()), 1)

    def test_an_answer_from_long_ago_is_not_given(self):
        self.island("wait_for_gate()\ntargets(2)\n")
        self.last_answer(3600, 1)
        first, first_out = self.refresh_in_background()
        second, second_out = self.in_background(self.health)
        time.sleep(0.3)
        self.open_gate()
        first.join()
        second.join()
        self.assertEqual(first_out + second_out, [self.expected("ok", 2)] * 2)
        self.assertEqual(len(self.island_calls()), 1)

    def test_our_own_targets_are_read_each_time(self):
        self.health()
        with open(self.mod.ACP_TARGETS_PATH, "w") as fh:
            row = {"name": "a", "cmd": "a", "permission": "work"}
            json.dump([row, dict(row, name="b"), {"name": "no command"}], fh)
        with open(self.mod.CLI_TARGETS_PATH, "w") as fh:
            json.dump([{"name": "a", "cmd": "a", "extract": "last-line"}], fh)
        self.assertEqual(self.health(), self.expected("missing", None, 2, 1))

    def test_a_bad_targets_file_counts_as_empty(self):
        row = {"name": "a", "permission": "work", "extract": "last-line"}
        bad_home = json.dumps([dict(row, cmd="~a\0b/c")])
        for name, kind in (
            ("ACP_TARGETS_PATH", "acp"),
            ("CLI_TARGETS_PATH", "cli"),
            ("A2A_TARGETS_PATH", "a2a"),
            ("NODES_PATH", "nodes"),
            ("PLUGINS_PATH", "plugins"),
        ):
            path = getattr(self.mod, name)
            for text in ("", "{", '{"a": 1}', "[" * 200000, bad_home):
                with open(path, "w") as fh:
                    fh.write(text)
                self.check_empty(kind, text[:40])
            # It cannot even be created.
            setattr(self.mod, name, os.path.join(self.dir, "gone", "targets.json"))
            self.check_empty(kind, "missing folder")
            setattr(self.mod, name, path)
            with open(path, "w") as fh:
                fh.write("[]")

    def check_empty(self, kind, what):
        self.assertEqual(self.health()["targets"][kind], 0, (kind, what))


if __name__ == "__main__":
    unittest.main()
