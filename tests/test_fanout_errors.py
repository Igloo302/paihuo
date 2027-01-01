"""Fan-in when a node or Vibe Island does not answer for a moment, or for good."""

import json
import os
import threading
import time
import unittest

from tests.harness import ServerCase
from tests.test_nodes import CUT, LIMIT, Later, Reply, StubNode, said, until

ISLANDS = ["isl-00000%d" % number for number in range(1, 7)]
ISLAND = ISLANDS[0]
FAILED = {"exit_code": 0, "found": True, "result": "FAIL on purpose", "stderr": ""}
NOTHING = {"exit_code": 0, "found": False, "result": "", "stderr": ""}
NO_ISLAND = {"exit_code": 1, "found": False, "result": "", "stderr": "no app"}
LATER = {"exit_code": 0, "found": True, "result": "of the later turn", "stderr": ""}
ANOTHER = "another message has gone into the session"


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

    def message(self, sid, **more):
        """Send one; returns the answer."""
        return self.call("POST", "/send", dict(more, sid=sid, text="one more"))


class StubCase(ErrorCase):
    """With one node, that says what the test wants."""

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

    def lost(self):
        """A batch whose conclusion did not come: its run, and the sid of its task."""
        self.mod.FANOUT_FETCH_SEC = 60
        self.says(said(404, error="oops"))  # It is not asked again at once.
        run = self.batch("box/cli:stub")
        answer, [row] = self.ask("run=" + run)
        self.assertLost(answer, "oops")
        self.says(LATER)
        return run, row["sid"]


class ConclusionTest(StubCase):
    """The turn on a node is over, but the node does not hand over its conclusion."""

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

    def test_it_may_be_lost_again_and_again(self):
        run, _sid = self.lost()
        for reason in ("still oops", "gone", "oops"):
            self.says(said(404, error=reason))
            self.assertLost(self.ask("run=" + run)[0], reason)
        self.says(FAILED)
        self.assertRow(self.ask("run=" + run)[1][0], result="FAIL on purpose", error=None)

    def test_a_node_that_is_gone_does_not_make_the_task_fail(self):
        """nodes.json may have a typing error for a moment. The turn is over all the same."""
        run, _sid = self.lost()
        with open(self.mod.NODES_PATH) as fh:
            nodes = fh.read()
        for broken in ("[]", nodes[:-1] + ","):
            with open(self.mod.NODES_PATH, "w") as fh:
                fh.write(broken)
            self.assertLost(self.ask("run=" + run)[0], "oops")
        with open(self.mod.NODES_PATH, "w") as fh:
            fh.write(nodes)
        self.assertRow(self.ask("run=" + run)[1][0], status="ok", result="of the later turn", error=None)

    def test_a_later_turn_that_still_runs_is_not_ok_either(self):
        """Nor is it when that one is over: somebody has sent a message on the node itself."""
        run, sid = self.lost()
        self.box.change(sid.partition("/")[2], activity="processing")
        # What comes after the timeout is in the next answer.
        until(lambda: ANOTHER in self.ask("run=" + run, timeout=1)[1][0]["error"])
        self.box.change(sid.partition("/")[2], activity="done")
        self.assertLost(self.ask("run=" + run)[0], ANOTHER)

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


class LaterTurnTest(StubCase):
    """A node knows only the conclusion of the latest turn. That is not the one of the turn before."""

    def test_a_message_after_the_end_of_a_task(self):
        for whole in (True, False):  # The beginning of a sid is enough for a node.
            run, sid = self.lost()
            self.box.script["/send"] = [{"exit_code": 0, "stdout": "", "stderr": ""}]
            self.assertEqual(self.message(sid if whole else sid[:-2])[0], 200)
            before = self.shows()
            for _ in range(2):
                self.assertLost(self.ask("run=" + run)[0], ANOTHER)
            self.assertEqual(self.shows(), before)
            # Whoever asks for the session gets what it has to say now.
            self.assertRow(self.ask("sids=" + sid)[1][0], status="ok", result="of the later turn", error=None)

    def test_a_message_that_the_node_did_not_take(self):
        run, sid = self.lost()
        failed = {"exit_code": 1, "stdout": "", "stderr": "no app"}
        refusals = [said(409, error="cli turn in progress"), said(401), said(503, error="paihuo is stopping")]
        for refusal in refusals + [failed, said(502, error="acp reopen failed", **failed)]:
            self.box.script["/send"] = [refusal]
            self.message(sid)
        deep = []
        for _ in range(200_000):
            deep = [deep]
        with self.assertRaises(self.mod.NodeError):  # It is too deep to pass on.
            self.mod.exec_send({"sid": sid, "text": "one more", "steer": deep})
        self.box.shut()
        self.assertEqual(self.message(sid)[1]["error"], "node unreachable")
        self.assertEqual(self.mod.MESSAGES, {})
        self.box.open()
        self.assertRow(self.ask("run=" + run)[1][0], status="ok", result="of the later turn", error=None)

    def test_a_message_that_the_node_may_have_taken(self):
        timeout = {"exit_code": 124, "stdout": "", "stderr": "timed out"}
        for answer in (CUT, Reply(200, b"{"), said(500, error="internal error"), said(504, error="timeout", **timeout)):
            run, sid = self.lost()
            self.box.script["/send"] = [answer]
            self.assertGreaterEqual(self.message(sid)[0], 500)
            self.assertLost(self.ask("run=" + run)[0], ANOTHER)

    def test_a_message_to_a_sid_that_is_too_short(self):
        """No paihuo finds a session by fewer than six characters, so this one has reached nobody."""
        self.box.script["/send"] = [CUT]
        for sid, taken in (("box/cli-s", False), ("box/cli-st", True)):
            run, _sid = self.lost()
            self.assertEqual(self.message(sid)[0], 504)
            answer, [row] = self.ask("run=" + run)
            if taken:
                self.assertLost(answer, ANOTHER)
            else:
                self.assertRow(row, status="ok", result="of the later turn", error=None)
        self.assertTrue(self.mod.same_session("box/a", "box/a"))  # Vibe Island may have such names.

    def test_a_message_that_is_still_on_its_way(self):
        run, sid = self.lost()
        there, go_on = threading.Event(), threading.Event()
        self.addCleanup(go_on.set)

        def slow(_request):
            there.set()
            go_on.wait(LIMIT)
            return said(409, error="cli turn in progress")

        self.box.script["/send"] = [slow]
        sending = Later(lambda: self.message(sid))
        self.assertTrue(there.wait(LIMIT))
        self.assertLost(self.ask("run=" + run)[0], ANOTHER)
        go_on.set()
        self.assertEqual(sending.answer()[0], 409)
        self.assertRow(self.ask("run=" + run)[1][0], status="ok", result="of the later turn", error=None)

    def test_a_message_that_is_refused_after_the_wait(self):
        """Nobody has seen that the session runs again, so nothing is settled yet."""
        run, sid = self.lost()
        there, go_on, sending = threading.Event(), threading.Event(), []
        self.addCleanup(go_on.set)

        def slow(_request):
            there.set()
            go_on.wait(LIMIT)
            return said(409, error="cli turn in progress")

        def wait(_request):
            if not sending:
                sending.append(Later(lambda: self.message(sid)))
                self.assertTrue(there.wait(LIMIT))

        self.box.script.update({"/send": [slow], "/wait": [wait]})
        self.ask("run=" + run, timeout=1)
        [task] = self.mod.get_batch_run(run).tasks
        until(lambda: ANOTHER in task["error"])  # The question may take longer than the wait.
        go_on.set()
        self.assertEqual(sending[0].answer()[0], 409)
        self.assertRow(self.ask("run=" + run)[1][0], status="ok", result="of the later turn", error=None)

    def test_a_message_while_the_conclusion_is_on_its_way(self):
        def slow(_request):
            self.assertEqual(self.message("box/cli-stub-%d" % len(self.box.sessions))[0], 200)
            return LATER

        for way, query in self.ways(slow, LATER):
            with self.subTest(way=way):
                self.assertLost(self.ask(query)[0], ANOTHER)
                answer, [row] = self.ask(query)
                if way == "batch":  # It is about its task for ever.
                    self.assertLost(answer, ANOTHER)
                else:
                    self.assertRow(row, status="ok", result="of the later turn", error=None)

    def test_a_message_before_the_end_was_noticed(self):
        """The node is slow to say that the first turn is over, and then the second one is, too."""

        def late(request):
            # Only Vibe Island knows `steer`: elsewhere this is a message like any other.
            self.assertEqual(self.message("box/" + request.query["sid"], steer=True)[0], 200)
            return {"sid": request.query["sid"], "activity": "processing", "timed_out": True}

        self.says(LATER)
        self.box.script["/wait"] = [late, None]
        self.assertLost(self.ask("run=" + self.batch("box/cli:stub"))[0], ANOTHER)
        self.box.script["/wait"] = [None]
        run, _sid = self.lost()
        self.box.script["/wait"] = [late, None]
        self.assertLost(self.ask("run=" + run)[0], ANOTHER)
        # A wait for a session is one for its latest turn.
        self.box.script["/wait"] = [late, None]
        [row] = self.ask("sids=" + self.start("box/cli:stub"))[1]
        self.assertRow(row, status="ok", result="of the later turn", error=None)

    def test_a_message_with_steer_goes_into_the_turn_of_a_task(self):
        """Somebody waits, and so the node is asked all the time. The turn goes on, and its conclusion counts."""
        self.says(dict(LATER, result="as steered"))
        self.box.script["/start"] = [{"exit_code": 0, "stdout": "", "stderr": "", "sid": ISLAND}]
        for way in ("batch", "sids"):
            with self.subTest(way=way):
                self.box.change(ISLAND, activity="processing")
                before = self.box.paths().count("/wait")
                query = "run=" + self.batch("box/claude") if way == "batch" else "sids=box/" + ISLAND
                waiting = Later(lambda query=query: self.ask(query)[1])
                until(lambda: self.box.paths().count("/wait") > before)
                self.assertEqual(self.message("box/" + ISLAND, steer=True)[0], 200)
                self.box.change(ISLAND, activity="done")
                self.assertRow(waiting.answer()[0], status="ok", result="as steered", error=None)
        run, sid = self.lost()
        self.assertEqual(self.message(sid, steer=True)[0], 200)
        self.assertLost(self.ask("run=" + run)[0], ANOTHER)  # That turn was over.

    def test_a_message_while_the_node_is_asked(self):
        """Its answer says that the turn is over, but it may be from before the message."""

        def wait(request):
            self.box.change(request.query["sid"], activity="processing")
            self.assertEqual(self.message("box/" + request.query["sid"])[0], 200)
            return {"sid": request.query["sid"], "activity": "done", "timed_out": False}

        def show(request):
            over = self.box.row(request.query["sid"])["activity"] == "done"
            return LATER if over else NOTHING

        self.box.script["/wait"] = [wait, None]
        self.says(show)
        sid = self.start("box/cli:stub")
        answer, [row] = self.ask("sids=" + sid, timeout=1)
        self.assertRow(row, activity="processing", status="running", result="", error=None)
        self.assertTrue(answer["timed_out"])
        self.box.change(sid.partition("/")[2], activity="done")
        self.assertRow(self.ask("sids=" + sid)[1][0], status="ok", result="of the later turn", error=None)

    def test_a_message_with_steer_while_the_node_is_asked(self):
        """If the session runs after that, it is the next turn: the one of the task was over before the message."""

        def wait(request):
            self.assertEqual(self.message("box/" + request.query["sid"], steer=True)[0], 200)
            return {"sid": ISLAND, "activity": "waiting_for_input", "timed_out": False}

        self.says(LATER)
        self.box.change(ISLAND)
        self.box.script["/start"] = [{"exit_code": 0, "stdout": "", "stderr": "", "sid": ISLAND}]
        for then in ("processing", None):
            self.box.script["/wait"] = [wait, {"sid": ISLAND, "activity": then, "timed_out": True}, None]
            run = self.batch("box/claude")
            for _ in range(2):
                [row] = self.ask("run=" + run)[1]
                if then:
                    self.assertRow(row, activity="waiting_for_input", status="failed", result="")
                    self.assertIn(ANOTHER, row["error"])
                else:
                    self.assertRow(row, activity="done", status="ok", result="of the later turn", error=None)

    def test_a_message_with_steer_that_arrives_after_the_end(self):
        """It was still on its way when the node said that the turn is over, and the next turn is a short one."""
        there, asked_again, sending = threading.Event(), threading.Event(), []
        self.addCleanup(asked_again.set)

        def send(_request):
            there.set()
            asked_again.wait(LIMIT)
            return {"exit_code": 0, "stdout": "", "stderr": ""}

        def wait(request):
            if sending:
                asked_again.set()
            else:
                sending.append(Later(lambda: self.message("box/" + request.query["sid"], steer=True)))
                self.assertTrue(there.wait(LIMIT))

        self.says(LATER)
        self.box.change(ISLAND)
        self.box.script["/start"] = [{"exit_code": 0, "stdout": "", "stderr": "", "sid": ISLAND}]
        self.box.script.update({"/send": [send], "/wait": [wait]})  # And then what a node says: it is over.
        run = self.batch("box/claude")
        for _ in range(2):
            self.assertLost(self.ask("run=" + run)[0], ANOTHER)
        self.assertEqual(sending[0].answer()[0], 200)

    def test_two_wait_for_a_batch_and_one_is_slow(self):
        """What the slow one brings is old by then, and there has been a message."""
        run, sid = self.lost()
        real, there, go_on = self.mod.exec_wait_sids, threading.Event(), threading.Event()
        self.addCleanup(go_on.set)

        def slow(*args, **options):
            answer = real(*args, **options)
            self.mod.exec_wait_sids = real
            there.set()
            go_on.wait(LIMIT)
            return answer

        self.mod.exec_wait_sids = slow
        first = Later(lambda: self.ask("run=" + run))
        self.assertTrue(there.wait(LIMIT))
        before = self.ask("run=" + run)[0]
        self.assertRow(before["sessions"][0], status="ok", result="of the later turn", error=None)
        self.assertEqual(self.message(sid)[0], 200)
        go_on.set()
        self.assertEqual(first.answer()[0], before)
        self.assertEqual(self.ask("run=" + run)[0], before)

    def test_a_message_while_the_wait_goes_on_for_others(self):
        self.says(LATER)
        done, slow = self.start("box/cli:stub"), self.start("box/cli:stub")
        real, over = self.mod.NodeWatch.follow, threading.Event()

        def follow(watch, sid, *route):
            real(watch, sid, *route)
            if sid == done:
                over.set()

        def wait(request):
            if "box/" + request.query["sid"] == slow:
                self.assertTrue(over.wait(LIMIT))
                self.assertEqual(self.message(done)[0], 200)

        self.mod.NodeWatch.follow = follow
        self.box.script["/wait"] = [wait]  # And then what a node says.
        first, second = self.ask("sids=%s,%s" % (done, slow))[1]
        self.assertRow(first, activity="done", status="failed", result="")
        self.assertIn(ANOTHER, first["error"])
        self.assertRow(second, status="ok", result="of the later turn", error=None)


class StrangeTest(StubCase):
    """A node may be broken or hostile. Its row still has the real reason, and no more than that."""

    def test_words_that_are_no_text(self):
        for strange in ({"a": 1}, ["x"], 5, 1.5, True):
            words = str(strange)
            with self.subTest(strange=strange):
                self.box.script["/start"] = [said(400, error="no such agent", stderr=strange)]
                [row] = self.ask("run=" + self.batch("box/cli:stub"))[1]
                self.assertRow(row, error="no such agent", result="FAIL no such agent", stderr=words)
                self.box.script["/start"] = [{"exit_code": 1, "stderr": strange, "stdout": strange}]
                [row] = self.ask("run=" + self.batch("box/cli:stub"))[1]
                self.assertRow(row, error=words, result="FAIL " + words, stderr=words)
                self.box.script["/start"] = [None]
                self.box.script["/wait"] = [said(400, error=strange, stderr=strange)]
                [row] = self.ask("run=" + self.batch("box/cli:stub"))[1]
                self.assertRow(row, error=words, result="FAIL " + words, stderr=words)
                if strange == 5:  # It takes a second.
                    [row] = self.ask("sids=" + self.start("box/cli:stub"), timeout=1)[1]
                    self.assertRow(row, activity=None, error=words, stderr=words)
                self.box.script["/wait"] = [None]
                for way, query in self.ways(said(404, error="gone", stderr=strange)):
                    answer, [row] = self.ask(query)
                    self.assertLost(answer, "gone")
                    self.assertEqual(row["stderr"], words, way)

    def test_a_row_stays_small(self):
        """The answer of a node may have 5 MB, and a batch keeps its rows."""
        long = "x" * 500_000
        body = dict.fromkeys(("error", "stderr", "attention", "activity", "duration_sec", "process_exit_code"), long)
        body.update(ignored=[long, "model", {}], timed_out=False)
        self.assertLess(len(json.dumps(body)), self.mod.REMOTE_ANSWER_MAX)  # Or none of it would arrive.
        for path, status, more in (
            ("/start", 400, {}),
            ("/start", 200, {}),
            ("/start", 200, {"sid": long}),
            ("/start", 200, {"sid": "cli-stub-1"}),
            ("/wait", 400, {}),
            ("/wait", 200, {"activity": "done"}),
            ("/wait", 200, {}),
            ("/show", 404, {}),
        ):
            sid = self.start("box/cli:stub")
            self.box.script[path] = [said(status, **dict(body, **more))]
            queries = ["run=" + self.batch("box/cli:stub", task_timeout=1)]
            queries += ["sids=" + sid] if path != "/start" else []
            for query in queries:
                with self.subTest(path=path, status=status, more=list(more), query=query):
                    answer, [row] = self.ask(query, timeout=10 if "run" in query else 1)
                    self.assertLess(len(json.dumps(answer)), 40_000)
                    self.assertIn(row["duration_sec"].__class__, (int, float, type(None)))
                    self.assertIsNone(row["process_exit_code"])
                    self.assertIn(row.get("ignored"), (None, ["model"]))
            self.box.script[path] = [None]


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
        self.sent = (0, "", "", False)  # The answer to `send`.
        self.calls = []
        self.mod.run_island = self.run_island

    def run_island(self, args, **_options):
        self.calls.append(args[0])
        if args[0] == "start":
            return 0, json.dumps({"sid": ISLAND}), "", False
        if args[0] == "send":
            return self.sent
        answers = self.shows if args[0] == "show" else self.answers
        answer = answers.pop(0) if len(answers) > 1 else answers[0]
        answer = answer() if callable(answer) else answer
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
                    self.wait(done)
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

    def test_an_island_that_is_not_there_does_not_make_the_task_fail(self):
        """Its command may be missing for a moment while it is updated. The turn is over all the same."""
        self.mod.FANOUT_FETCH_SEC = 0.6
        self.answers, self.shows = ["done"], [self.WAYS["it fails"]]
        query = "run=" + self.batch("claude")
        before = self.ask(query)[0]
        self.assertLost(before, "show failed")
        where, self.mod.ISLAND = self.mod.ISLAND, "/nonexistent/island"
        self.answers = [(127, "", "no such file", False)]
        self.assertEqual(self.ask(query)[0], before)
        self.mod.ISLAND, self.answers, self.shows = where, ["done"], ["RESULT: well done"]
        self.assertRow(self.ask(query)[1][0], status="ok", result="well done", error=None)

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

    def test_a_row_stays_small(self):
        """As with a node."""
        self.shows = ["RESULT: fine"]
        self.assertEqual(self.call("POST", "/start", {"target": "claude", "text": "hello", "run": "lab"})[0], 200)
        for activity in ("processing", "done"):
            row = {"sid": ISLAND, "activity": activity, "attention": "x" * 200_000}
            self.answers = [(0, json.dumps({"sessions": [row]}), "", False)]
            for query in ("run=" + self.batch("claude"), "sids=" + ISLAND, "run=lab"):
                with self.subTest(activity=activity, query=query):
                    [row] = self.ask(query, timeout=1)[1]
                    self.assertEqual((row["activity"], len(row["attention"])), (activity, self.mod.MAX_CHARS))

    def assertLater(self, query="sids=" + ISLAND):
        """This one tells of the latest turn, and that is right."""
        self.assertRow(self.ask(query)[1][0], status="ok", result="of the later turn", error=None)

    def test_a_message_after_the_end_of_a_task(self):
        for sent, steer, taken in (
            ((0, "", "", False), False, True),
            ((0, "", "", False), True, True),
            ((124, "", "island timed out after 60s", True), False, True),  # Nobody knows.
            ((1, "", "no app", False), False, False),
        ):
            with self.subTest(sent=sent, steer=steer):
                self.mod.FANOUT_FETCH_SEC = 0.5
                self.answers, self.shows, self.sent = ["done"], [self.WAYS["it fails"]], sent
                query = "run=" + self.batch("claude")
                self.assertLost(self.ask(query)[0], "show failed")
                self.mod.FANOUT_FETCH_SEC = 60
                self.shows = ["RESULT: of the later turn"]
                self.message(ISLAND, steer=steer)
                for _ in range(2 * taken):
                    self.assertLost(self.ask(query)[0], ANOTHER)
                self.assertLater()
                if not taken:
                    self.assertLater(query)

    def test_a_message_during_the_turn_of_a_task(self):
        """The turn that ends then may be the next one, and only Vibe Island could tell."""
        self.answers, self.shows = ["processing"], ["RESULT: of the later turn"]
        query = "run=" + self.batch("claude")
        self.assertEqual(self.message(ISLAND)[0], 200)
        self.answers = ["done"]
        self.assertLost(self.ask(query)[0], ANOTHER)
        # A wait for a session is one for its latest turn.
        self.answers = [lambda: self.message(ISLAND) and "processing", "done"]
        self.assertLater()

    def test_a_message_with_steer_goes_into_the_turn_of_a_task(self):
        """That turn goes on with it, and its conclusion is the one of the task."""
        self.mod.FANOUT_FETCH_SEC = 0.6
        self.answers, self.shows = ["processing"], [self.WAYS["it fails"]]
        query = "run=" + self.batch("claude")
        until(lambda: "sessions" in self.calls)
        self.assertEqual(self.message(ISLAND, steer=True)[0], 200)
        self.answers = ["done"]
        self.assertLost(self.ask(query)[0], "show failed")
        self.shows = ["RESULT: as steered"]
        for _ in range(2):
            self.assertRow(self.ask(query)[1][0], status="ok", result="as steered", error=None)

    def test_a_message_during_a_look(self):
        """The look says that the turn is over, but it may be from before the message."""

        def look():
            self.assertEqual(self.message(ISLAND, steer=True)[0], 200)
            return "done"

        self.answers, self.shows = [look, "processing"], ["still at it"]
        answer, [row] = self.ask("sids=" + ISLAND, timeout=1)
        self.assertRow(row, activity="processing", status="running", result="", error=None)
        self.assertTrue(answer["timed_out"])
        self.answers, self.shows = ["done"], ["RESULT: of the later turn"]
        self.assertLater()
        # In a batch, the next turn runs if the session does: the first one was over before the message.
        self.answers = [look, "processing", "done"]
        query = "run=" + self.batch("claude")
        for _ in range(2):
            self.assertLost(self.ask(query)[0], ANOTHER)
        # If it does not run, the message has gone into the turn that is over now.
        self.answers = [look, "done"]
        self.assertLater("run=" + self.batch("claude"))

    def test_the_beginning_of_a_sid_is_enough(self):
        whole, short = ISLAND, ISLAND[:6]
        self.answers = [(0, json.dumps([{"sid": whole, "activity": "done"}]), "", False)]
        for waited, sent in ((whole, short), (short, whole)):
            self.shows = [lambda: self.message(sent) and "RESULT: of the later turn"]
            [row] = self.ask("sids=" + waited)[1]
            self.assertRow(row, activity="done", status="failed", result="")
            self.assertIn(ANOTHER, row["error"])

    def test_a_message_while_the_conclusion_is_on_its_way(self):
        def slow():
            self.assertEqual(self.message(ISLAND)[0], 200)
            return "RESULT: of the later turn"

        for way, query in self.ways(slow, "RESULT: of the later turn"):
            with self.subTest(way=way):
                self.assertLost(self.ask(query)[0], ANOTHER)
                if way == "batch":  # It is about its task for ever.
                    self.assertLost(self.ask(query)[0], ANOTHER)
                else:
                    self.assertLater(query)

    def test_a_message_while_the_wait_goes_on_for_others(self):
        def look(*activities):
            rows = [{"sid": sid, "activity": activity} for sid, activity in zip(ISLANDS, activities)]
            return 0, json.dumps({"sessions": rows}), "", False

        self.answers = [look("done", "processing"), lambda: self.message(ISLAND) and look("processing", "done")]
        self.shows = ["RESULT: of the later turn"]
        first, second = self.ask("sids=%s,%s" % tuple(ISLANDS[:2]))[1]
        self.assertRow(first, activity="done", status="failed", result="")
        self.assertIn(ANOTHER, first["error"])
        self.assertRow(second, status="ok", result="of the later turn", error=None)

    def test_a_look_from_before_a_message_is_not_shared(self):
        """It says that the turn is over, but by now the next one runs."""
        lock = self.mod.SESSIONS_LOCK
        for steer in (False, True):
            with self.subTest(steer=steer):
                self.mod.SESSIONS_LOCK = lock
                self.look_from_before(steer)

    def look_from_before(self, steer):
        looks, go_on, at_the_door = threading.Event(), threading.Event(), threading.Semaphore(0)
        self.addCleanup(go_on.set)

        class Door(object):
            real = self.mod.SESSIONS_LOCK

            def __enter__(self):
                at_the_door.release()
                self.real.acquire()

            def __exit__(self, *_exc):
                self.real.release()

        def slow():
            looks.set()
            go_on.wait(LIMIT)
            return "done"

        self.mod.SESSIONS_LOCK, self.answers = Door(), [slow, "processing"]
        began = time.monotonic()
        first = Later(lambda: self.mod.island_sessions(began))
        self.assertTrue(looks.wait(LIMIT))
        self.assertEqual(self.message(ISLAND, steer=steer)[0], 200)
        second = Later(lambda: self.mod.island_sessions(began))
        for _ in range(2):
            self.assertTrue(at_the_door.acquire(timeout=LIMIT))
        go_on.set()
        self.assertIn('"done"', first.answer()[1])
        self.assertIn('"processing"', second.answer()[1])


if __name__ == "__main__":
    unittest.main()
