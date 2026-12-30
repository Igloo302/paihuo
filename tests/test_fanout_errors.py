"""Fan-in when a node or Vibe Island does not answer for a moment, or for good."""

import json
import os
import time
import unittest

from tests.harness import ServerCase
from tests.test_nodes import CUT, Later, Reply, StubNode, said

ISLANDS = ["isl-00000%d" % number for number in range(1, 7)]
ISLAND = ISLANDS[0]
FAILED = {"exit_code": 0, "found": True, "result": "FAIL on purpose", "stderr": ""}
NOTHING = {"exit_code": 0, "found": False, "result": "", "stderr": ""}
NO_ISLAND = {"exit_code": 1, "found": False, "result": "", "stderr": "no app"}


class ErrorCase(ServerCase):
    def setUp(self):
        super().setUp()
        self.mod.FANOUT_FETCH_SEC = 3
        self.mod.FANOUT_NODE_ERROR_SEC = 3
        self.mod.NODE_RETRY_SEC = 0.05

    def ask(self, query, timeout=20):
        """The answer to /wait, and its rows."""
        status, answer = self.call("GET", "/wait?timeout=%d&%s" % (timeout, query))
        self.assertEqual(status, 200, answer)
        return answer, answer["sessions"]

    def batch(self, *targets, **more):
        """Start a batch; returns its run."""
        body = dict(more, text="hello", tasks=[{"target": target} for target in targets])
        status, answer = self.call("POST", "/start", body)
        self.assertEqual(status, 200, answer)
        return answer["run"]

    def assertRow(self, row, **fields):
        self.assertEqual({key: row.get(key) for key in fields}, fields, row)

    def assertLost(self, answer, reason):
        """It is over and no success, and the reader learns what to do."""
        [row] = answer["sessions"]
        self.assertRow(row, activity="done", status="failed", result="")
        for part in ("the turn is over", "could not be fetched", "show", "extract=result", reason):
            self.assertIn(part, row["error"])
        self.assertFalse(answer["timed_out"])
        self.assertEqual((answer["counts"]["ok"], answer["counts"]["failed"]), (0, 1))
        first, line = answer["summary"].split("\n")
        self.assertEqual(first, "0/1 ok, 1 failed")
        self.assertIn("extract=result", line)


class ConclusionTest(ErrorCase):
    """The turn on a node is over, but the node does not hand over its conclusion."""

    def setUp(self):
        super().setUp()
        self.box = StubNode()
        self.addCleanup(self.box.close)
        with open(os.path.join(self.dir, "box.token"), "w") as fh:
            fh.write(self.box.key)
        entry = {"name": "box", "url": self.box.url, "token_file": "box.token"}
        with open(self.mod.NODES_PATH, "w") as fh:
            json.dump([entry], fh)

    def says(self, *answers):
        """What the node answers from now on when it is asked for a conclusion."""
        self.box.script["/show"] = list(answers)

    def ways(self, *answers):
        """Every way to wait for one task: (its name, the query)."""
        self.says(*answers)
        sid = self.start("box/cli:stub")
        yield "sids", "sids=" + sid
        self.says(*answers)
        self.start("box/cli:stub", run="with-" + sid)
        yield "summary", "summary=true&run=with-" + sid
        self.says(*answers)
        yield "batch", "run=" + self.batch("box/cli:stub")

    def shows(self):
        return self.box.paths().count("/show")

    def test_it_is_asked_again(self):
        troubles = {"an error": said(500, error="oops"), "a proxy": Reply(502, b"<html>")}
        troubles.update({"a cut connection": CUT, "its own Island": NO_ISLAND})
        for name, trouble in troubles.items():
            for way, query in self.ways(trouble, trouble, FAILED):
                with self.subTest(way=way, trouble=name):
                    answer, [row] = self.ask(query)
                    self.assertRow(row, status="failed", result="FAIL on purpose", error=None)
                    self.assertFalse(answer["timed_out"])

    def test_a_node_that_restarts(self):
        sid = self.start("box/cli:stub")

        def restart(_request):
            self.box.shut()
            Later(lambda: time.sleep(0.5) or self.box.open())
            return CUT

        self.says(restart, FAILED)
        self.assertRow(self.ask("sids=" + sid)[1][0], result="FAIL on purpose", error=None)

    def test_an_answer_that_takes_most_of_the_time(self):
        """Vibe Island on the node may be slow, and then it is slow every time."""
        for way, query in self.ways(lambda _request: time.sleep(1.6) or FAILED):
            with self.subTest(way=way):
                [row] = self.ask(query)[1]
                self.assertRow(row, status="failed", result="FAIL on purpose", error=None)

    def test_it_is_never_ok_without_it(self):
        self.mod.FANOUT_NODE_ERROR_SEC = 60  # The place in the batch is free long before.
        for trouble, reason in (
            (said(500, error="oops", stderr="why"), "oops"),
            (self.box.hold, "no answer from node"),
            (NO_ISLAND, "show failed"),
            (Reply(200, b"{}"), "invalid answer from node"),
        ):
            for way, query in self.ways(trouble):
                with self.subTest(way=way, reason=reason):
                    self.mod.FANOUT_FETCH_SEC = 0.6
                    asked = time.monotonic()
                    answer, [row] = self.ask(query)
                    self.assertLess(time.monotonic() - asked, 10)
                    self.assertLost(answer, reason)
                    if reason == "oops":
                        self.assertEqual(row["stderr"], "why")
                    # Nothing is lost: whoever waits again, as before, gets it.
                    self.mod.FANOUT_FETCH_SEC = 10
                    self.says(FAILED)
                    answer, [row] = self.ask(query)
                    self.assertRow(row, activity="done", status="failed", result="FAIL on purpose")
                    self.assertNotIn("error", row)
                    self.assertNotIn("stderr", row)
                    self.assertFalse(answer["timed_out"])

    def test_the_conclusion_may_be_good_after_all(self):
        self.mod.FANOUT_FETCH_SEC = 1
        self.says(said(500, error="oops"))
        run = self.batch("box/cli:stub", "cli:echo")
        answer, rows = self.ask("run=" + run)
        self.assertEqual([row["status"] for row in rows], ["failed", "ok"])
        self.says(None)
        answer, rows = self.ask("run=" + run)
        self.assertEqual([row["result"] for row in rows], ["fine", "answer to hello"])
        self.assertEqual(answer["counts"]["ok"], 2)
        self.says(FAILED)  # Now the row stays as it is.
        self.assertEqual(self.ask("run=" + run)[0], answer)

    def test_a_later_turn_that_still_runs_is_not_ok_either(self):
        self.mod.FANOUT_FETCH_SEC = 1
        self.says(said(500, error="oops"))
        run = self.batch("box/cli:stub")
        before, [row] = self.ask("run=" + run)
        sid = row["sid"].partition("/")[2]
        self.box.change(sid, activity="processing")
        self.says(NOTHING)
        self.assertEqual(self.ask("run=" + run, timeout=1)[0], before)
        self.says(FAILED)
        self.box.change(sid, activity="done")
        self.assertRow(self.ask("run=" + run)[1][0], result="FAIL on purpose", error=None)

    def test_an_error_that_stays_is_not_asked_about_again(self):
        for way, query in self.ways(said(404, error="sid not found")):
            before = self.shows()
            with self.subTest(way=way):
                self.assertLost(self.ask(query)[0], "sid not found")
                # Perhaps by the batch and then by the one who waits for it.
                self.assertLessEqual(self.shows() - before, 2)

    def test_a_turn_without_a_conclusion_is_still_ok(self):
        for number, (way, query) in enumerate(self.ways(NOTHING), 1):
            with self.subTest(way=way):
                [row] = self.ask(query)[1]
                self.assertRow(row, activity="done", status="ok", result="", error=None)
                self.assertEqual(self.shows(), number)

    def test_a_later_wait_for_a_batch_keeps_its_timeout(self):
        self.says(said(404, error="sid not found"))
        run = self.batch("box/cli:stub")
        before = self.ask("run=" + run)[0]
        self.says(self.box.hold)
        asked = time.monotonic()
        self.assertEqual(self.ask("run=" + run, timeout=1)[0], before)
        self.assertLess(time.monotonic() - asked, 2.5)

    def test_a_node_whose_island_fails_once(self):
        """A batch goes on then, as it does when the node gives no answer."""
        for status, error in ((502, "sessions failed"), (504, "timeout"), (500, "oops")):
            trouble = said(status, error=error, stderr="no app")
            with self.subTest(error=error):
                self.box.script["/wait"] = [trouble, trouble, None]
                [row] = self.ask("run=" + self.batch("box/cli:stub"))[1]
                self.assertRow(row, activity="done", status="ok", result="fine", error=None)
        self.mod.FANOUT_NODE_ERROR_SEC = 0.5
        self.box.script["/wait"] = [said(502, error="sessions failed")]
        [row] = self.ask("run=" + self.batch("box/cli:stub"))[1]
        self.assertRow(row, activity="failed", status="failed", result="FAIL sessions failed")

    def test_a_node_that_refuses_ends_the_task_at_once(self):
        self.mod.FANOUT_NODE_ERROR_SEC = 60
        for status, error in ((401, "node refused the key"), (409, "ambiguous sid")):
            self.box.script["/wait"] = [said(status, error=error)]
            [row] = self.ask("run=" + self.batch("box/cli:stub"))[1]
            self.assertRow(row, status="failed", error=error, result="FAIL " + error)

    def test_a_task_that_waits_for_it_does_not_hold_up_the_end_of_paihuo(self):
        self.mod.FANOUT_FETCH_SEC = 60
        self.says(said(500, error="oops"))
        run = self.batch("box/cli:stub")
        waiting = Later(lambda: self.ask("run=" + run, timeout=60))
        deadline = time.monotonic() + 20
        while not self.shows() and time.monotonic() < deadline:
            time.sleep(0.02)
        asked = time.monotonic()
        self.mod.STOPPING.set()
        answer, _rows = waiting.answer()
        self.assertLess(time.monotonic() - asked, 10)
        self.assertLost(answer, "oops")


class IslandTest(ErrorCase):
    """Vibe Island fails, or does not answer in time, while the session goes on."""

    WAYS = {
        "it fails": (1, "", "no app", False),
        "it is slow": (124, "", "island timed out after 60s", True),
        "it talks nonsense": (0, "not json", "", False),
    }

    def setUp(self):
        super().setUp()
        self.fake_island("")  # So that it is installed.
        self.answers = []  # To `sessions`. Each is used once, the last one repeats.
        self.shows = ["RESULT: well done"]  # The same for `show`.
        self.calls = []
        self.mod.run_island = self.run_island

    def run_island(self, args, **_options):
        self.calls.append(args[0])
        if args[0] == "start":
            return 0, json.dumps({"sid": ISLAND}), "", False
        answers = self.shows if args[0] == "show" else self.answers
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(answer, tuple):
            return answer
        if args[0] == "show":
            return 0, json.dumps({"sid": args[1], "items": [{"text": answer}]}), "", False
        rows = [{"sid": sid, "activity": answer} for sid in ISLANDS] if answer else []
        return 0, json.dumps({"sessions": rows}), "", False

    def ways(self, *shows):
        """The turn is over, and `show` answers that: (name of the way, the query)."""
        self.answers, self.shows = ["done"], list(shows)
        yield "sids", "sids=" + ISLAND
        self.shows = list(shows)
        yield "batch", "run=" + self.batch("claude")

    def test_one_failure_does_not_end_the_wait(self):
        for name, trouble in self.WAYS.items():
            for way in ("sids", "batch"):
                with self.subTest(name=name, way=way):
                    self.answers = ["processing", trouble, trouble, "processing", "done"]
                    query = "sids=" + ISLAND if way == "sids" else "run=" + self.batch("claude")
                    answer, [row] = self.ask(query)
                    self.assertRow(row, activity="done", status="ok", result="well done")
                    self.assertNotIn("error", row)
                    self.assertFalse(answer["timed_out"])

    def test_the_first_look_may_fail(self):
        for way in ("sids", "batch"):
            self.answers = [self.WAYS["it fails"], "done"]
            query = "sids=" + ISLAND if way == "sids" else "run=" + self.batch("claude")
            self.assertRow(self.ask(query)[1][0], status="ok", result="well done")

    def test_with_sids_it_is_asked_until_the_time_is_up(self):
        closed = "/sbin/launchd\n"
        for name, trouble in self.WAYS.items():
            for programs in ("", closed):
                with self.subTest(name=name, closed=bool(programs)):
                    self.mod.running_programs = lambda programs=programs: programs
                    self.answers = [trouble]
                    done = self.start("cli:echo")
                    answer, rows = self.ask("sids=%s,%s" % (ISLAND, done), timeout=1)
                    self.assertTrue(answer["timed_out"])
                    self.assertRow(rows[0], sid=ISLAND, activity=None, status="failed", result="")
                    if programs:
                        self.assertEqual(rows[0]["error"], "island not running")
                    self.assertTrue(rows[0]["error"])
                    self.assertRow(rows[1], status="ok", result="answer to hello")
                    self.answers = ["done"]
                    self.assertRow(self.ask("sids=" + ISLAND)[1][0], status="ok", error=None)

    def test_the_run_of_a_single_task_with_summary_is_the_same(self):
        self.answers = ["processing", self.WAYS["it fails"], "done"]
        body = {"target": "claude", "text": "hello", "run": "alone"}
        self.assertEqual(self.call("POST", "/start", body)[1]["sid"], ISLAND)
        answer, [row] = self.ask("summary=true&run=alone")
        self.assertRow(row, status="ok", result="well done", error=None)

    def test_without_island_nobody_waits_for_it(self):
        self.mod.ISLAND = os.path.join(self.dir, "no-island")
        self.answers = [(127, "", "no such file", False)]
        asked = time.monotonic()
        answer, [row] = self.ask("sids=" + ISLAND)
        self.assertLess(time.monotonic() - asked, 10)
        self.assertFalse(answer["timed_out"])
        self.assertRow(row, activity="failed", status="failed", result="FAIL sessions failed")

    def test_a_batch_gives_up_after_a_while(self):
        self.mod.FANOUT_NODE_ERROR_SEC = 1
        self.answers = [self.WAYS["it fails"]]
        asked = time.monotonic()
        answer, [row] = self.ask("run=" + self.batch("claude"))
        self.assertGreaterEqual(time.monotonic() - asked, 1)
        self.assertRow(row, activity="failed", status="failed", error="no app", result="FAIL no app")
        self.assertFalse(answer["timed_out"])

    def test_only_failures_in_a_row_count(self):
        self.mod.FANOUT_NODE_ERROR_SEC = 0.4
        self.answers = [self.WAYS["it fails"], "processing"] * 10 + ["done"]
        [row] = self.ask("run=" + self.batch("claude"))[1]
        self.assertRow(row, status="ok", result="well done", error=None)

    def test_the_timeout_of_a_task_still_counts(self):
        self.mod.FANOUT_NODE_ERROR_SEC = 60
        self.answers = [self.WAYS["it fails"]]
        [row] = self.ask("run=" + self.batch("claude", task_timeout=1))[1]
        self.assertRow(row, status="timed_out", error="task timeout after 1s")

    def test_a_failure_does_not_say_that_the_session_is_gone(self):
        """Only the time counts in which Island answers and does not list it."""
        self.mod.WAIT_MISSING_SEC = 1.5
        self.mod.FANOUT_NODE_ERROR_SEC = 60  # On a slow computer the trouble lasts longer.
        trouble = [self.WAYS["it fails"]] * 32  # At least 1.6 seconds.
        for way in ("sids", "batch"):
            self.answers = trouble + ["", "done"]
            query = "sids=" + ISLAND if way == "sids" else "run=" + self.batch("claude")
            with self.subTest(way=way):
                self.assertRow(self.ask(query)[1][0], activity="done", status="ok")

    def test_a_session_that_is_gone_while_island_fails_now_and_then(self):
        self.mod.WAIT_MISSING_SEC = 0.5
        for way in ("sids", "batch"):
            self.answers = ([""] * 4 + [self.WAYS["it fails"]]) * 200
            query = "sids=" + ISLAND if way == "sids" else "run=" + self.batch("claude")
            with self.subTest(way=way):
                answer, [row] = self.ask(query)
                self.assertRow(row, activity="missing", status="failed")
                self.assertFalse(answer["timed_out"])

    def test_a_look_that_would_end_after_the_timeout_is_not_begun(self):
        def hangs(args, **_options):
            self.calls.append(args[0])
            time.sleep(0.8)
            return self.WAYS["it is slow"]

        self.mod.run_island = hangs
        answer, [row] = self.ask("sids=" + ISLAND, timeout=1)
        self.assertTrue(answer["timed_out"])
        self.assertRow(row, activity=None, status="failed", error="timeout", result="")
        self.assertEqual(self.calls, ["sessions"])

    def test_the_conclusion_is_asked_for_again(self):
        for name, trouble in self.WAYS.items():
            for way, query in self.ways(trouble, trouble, "RESULT: FAIL on purpose"):
                with self.subTest(way=way, name=name):
                    answer, [row] = self.ask(query)
                    self.assertRow(row, activity="done", status="failed", error=None)
                    self.assertEqual(row["result"], "FAIL on purpose")
                    self.assertFalse(answer["timed_out"])

    def test_it_is_never_ok_without_its_conclusion(self):
        self.mod.FANOUT_FETCH_SEC = 0.6
        for name, trouble in self.WAYS.items():
            reason = "timeout" if name == "it is slow" else "show failed"
            for way, query in self.ways(trouble):
                with self.subTest(way=way, name=name):
                    self.assertLost(self.ask(query)[0], reason)
                    self.shows = ["RESULT: FAIL on purpose"]
                    [row] = self.ask(query)[1]
                    self.assertRow(row, status="failed", result="FAIL on purpose", error=None)

    def test_many_lost_conclusions_take_no_longer_than_one(self):
        self.mod.FANOUT_FETCH_SEC = 1.5
        self.answers, self.shows = ["done"], [self.WAYS["it fails"]]
        asked = time.monotonic()
        answer, rows = self.ask("sids=" + ",".join(ISLANDS))
        self.assertLess(time.monotonic() - asked, 5)
        self.assertEqual(answer["counts"]["failed"], len(ISLANDS))

    def test_a_turn_without_a_conclusion_is_still_ok(self):
        for number, (way, query) in enumerate(self.ways("no such line"), 1):
            with self.subTest(way=way):
                [row] = self.ask(query)[1]
                self.assertRow(row, activity="done", status="ok", result="", error=None)
                self.assertEqual(self.calls.count("show"), number)

    def test_show_does_not_hide_that_island_talks_nonsense(self):
        """Another paihuo would take it for a turn without a conclusion."""
        self.shows = [self.WAYS["it talks nonsense"]]
        status, answer = self.call("GET", "/show?extract=result&sid=" + ISLAND)
        self.assertEqual((status, answer["found"], answer["result"]), (200, False, ""))
        self.assertEqual((answer["exit_code"], answer["stderr"]), (1, "failed to parse show"))


if __name__ == "__main__":
    unittest.main()
