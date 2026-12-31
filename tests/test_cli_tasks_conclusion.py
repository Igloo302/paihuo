"""The task is over, but its conclusion does not come, comes late, or is cut."""

import functools
import os
import threading
import time
import unittest
from unittest import mock

import paihuo_tasks
from tests.test_cli_tasks import TasksCase
from tests.test_cli_tasks_service import ServiceCase, called, running

SID = running()["sessions"][0]["sid"]
SHORT = SID[:12]
LONG = "3 of 9 tests " * 30 + "FAILED"  # The end is what counts.


def over(result, **fields):
    """The answer to /wait for one task that is over."""
    return running(**dict({"activity": "done", "status": "ok", "result": result}, **fields))


def unread(reason="show failed", **fields):
    """The same if the service could not fetch the conclusion."""
    error = "the turn is over, but its conclusion could not be fetched: "
    error += "wait again, or use show with extract=result (%s)" % reason
    return over("", **dict({"status": "failed", "error": error}, **fields))


class HeldCase(ServiceCase):
    def held(self):
        """An answer that does not come."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        return 200, lambda: gate.wait(20) and {}

    def timed(self, *args, **options):
        """(seconds, stdout, stderr)"""
        began = time.monotonic()
        out, err = self.paihuo(*args, **options)
        return time.monotonic() - began, out, err


class UnreadTest(HeldCase):
    """The service says "failed", but nobody knows how the task went."""

    ASK = (("run", "cli:say", "x"), ("send", SID, "x"), ("wait", SID))

    def unread_program(self, *waits, reason="show failed"):
        waits = [(200, answer) for answer in waits]
        return self.program(
            start=[(200, unread(reason))], send=[(200, {"sid": SID})], wait=waits, show=[(500, {})]
        )

    def test_it_is_no_failure(self):
        # "no answer from node" alone would mean that the task may still run.
        for reason in ("show failed", "no answer from node", "HTTP 500 (from a proxy)"):
            program = self.unread_program(unread(reason), reason=reason)
            asked = [args + ("--timeout", "1") for args in self.ASK]
            answers = self.at_once(
                *[functools.partial(how, *args, code=4) for how in (self.paihuo, self.json) for args in asked]
            )
            for (out, err), said in zip(answers, answers[len(asked):]):
                self.assertEqual(out, "")
                self.assertIn("[没取到] 已经结束，但结论没取到（%s）\n" % reason, err)
                self.assertIn("不要重新派。接着等：paihuo wait %s --timeout 1\n" % SHORT, err)
                for wrong in ("FAIL", "失败", "extract=result", "可能还在做", "还在做"):
                    self.assertNotIn(wrong, err)
                self.assertEqual(said["code"], "no_conclusion")
                self.assertIn("不要重新派", said["message"])
                self.assertEqual(said["hints"], ["接着等：paihuo wait %s --timeout 1" % SID])
                self.assertEqual(said["sessions"][0]["result"], "")
            self.assertNotIn("/show", program.seen)  # The service has just tried it.

    def test_it_asks_again(self):
        good = over("all is well")

        def ask(how, args, *waits, **options):
            port = str(self.unread_program(*waits).port)
            return lambda: how(*args, PAIHUO_PORT=port, **options)

        run, send, wait = self.ASK  # The first two are told at once, and all three of them twice.
        *asked, failed, next_one = self.at_once(
            ask(self.paihuo, run, unread(), good),
            ask(self.paihuo, send, unread(), good),
            ask(self.paihuo, wait, unread(), unread(), good),
            ask(self.json, ("wait", SID), unread(), over("FAIL two tests", status="failed"), code=1),
            # Somebody has sent the next message meanwhile.
            ask(self.paihuo, ("wait", SID), unread(), running(), good),
        )
        for out, err in asked:
            self.assertEqual(out, "all is well\n")
            self.assertEqual(err.count("已经结束，但结论没取到（show failed），还在试\n"), 1, err)
        self.assertEqual(failed["code"], "task_failed")
        self.assertEqual(next_one[0], "all is well\n")

    def test_it_does_not_ask_for_ever(self):
        """Without --timeout too: the machine may have lost the session."""
        program = self.unread_program(unread())
        self.assertGreaterEqual(paihuo_tasks.UNREAD_SEC, 30)
        env = {"PAIHUO_HOME": self.dir, "PAIHUO_PORT": str(program.port)}
        with mock.patch.object(paihuo_tasks, "UNREAD_SEC", 2):
            code, out, err = called("wait", SID, **env)
        self.assertEqual((code, out), (4, ""))
        self.assertTrue(err.endswith("接着等：paihuo wait %s\n" % SHORT), err)
        self.assertLess(program.seen.count("/wait"), 5)  # Also if it is refused at once.

    def test_among_others(self):
        """It counts more than a failure: whoever reads that would not wait any longer."""
        bad = over("FAIL two tests", id="t2", sid=SID.replace("cli-1", "cli-2"), status="failed")
        good = over("fine", id="t3", sid=SID.replace("cli-1", "cli-3"))
        rows = [answer["sessions"][0] for answer in (unread(), bad, good)]
        answer = dict(good, sessions=rows)
        self.program(start=[(200, answer)], wait=[(200, answer)], show=[(500, {})])
        run = ("run", "cli:say", "cli:say", "cli:say", "x", "--timeout", "1")
        out, err = self.paihuo(*run, code=4)
        self.assertEqual(
            out.splitlines(),
            [
                "[没取到] cli:say  %s  已经结束，但结论没取到（show failed）" % SHORT,
                "[失败] cli:say  cli-22345678  FAIL two tests",
                "[完成] cli:say  cli-32345678  fine",
            ],
        )
        self.assertRegex(err, r"接着等：paihuo wait run-[0-9a-f]{12}-3 --timeout 1\n$")
        self.assertEqual(self.json(*run, code=4)["code"], "no_conclusion")
        rows[1] = running(id="t2")["sessions"][0]
        self.assertEqual(self.json(*run, code=4)["code"], "still_running")

    def test_another_message_has_come_before_it(self):
        """For a task it never comes then, and nobody is sent in a circle."""
        error = "the turn is over, but its conclusion could not be fetched: wait with sids, or use show with "
        error += "extract=result, for that of the latest turn (another message has gone into the session)"
        rows = [unread(error=error)["sessions"][0]]
        rows.append(over("fine", id="t2", sid=SID.replace("cli-1", "cli-2"))["sessions"][0])
        answer = {"sessions": rows, "counts": {}, "timed_out": False}
        program = self.program(start=[(200, answer)], wait=[(200, answer)])
        run = ("run", "cli:say", "cli:say", "x")
        out, err = self.paihuo(*run, code=4)
        self.assertIn("结论没取到（another message has gone into the session）\n", out)
        self.assertNotIn("还在试", err)
        self.assertTrue(err.endswith("不要重新派。最近一轮的结论：paihuo wait %s\n" % SHORT), err)
        said = self.json(*run, code=4)
        self.assertEqual((said["code"], said["hints"]), ("no_conclusion", ["最近一轮的结论：paihuo wait " + SID]))
        self.assertNotIn("/wait", program.seen)
        # Whoever waits for the session wants to know of its latest turn.
        self.program(wait=[(200, {"sessions": rows[:1], "counts": {}}), (200, over("all is well"))])
        self.assertEqual(self.paihuo("wait", SID)[0], "all is well\n")

    def test_with_a_question(self):
        """It is not known whether there is a conclusion, so it does not ask the user."""
        answer = unread(attention="question", activity="waiting_for_input")
        self.program(wait=[(200, answer)])
        said = self.json("wait", SID, "--timeout", "1", code=4)
        self.assertEqual(said["code"], "no_conclusion")


class IslandConclusionTest(TasksCase):
    """The same with a real service, and a Vibe Island that is not well."""

    def test_the_conclusion_comes_later(self):
        self.mod.FANOUT_FETCH_SEC, self.mod.NODE_RETRY_SEC = 1, 0.05
        well = os.path.join(self.dir, "well")
        sid = "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d"
        self.fake_island(
            "import os\n"
            "row = {'sid': %r, 'agent': 'claude', 'activity': 'done'}\n"
            "if args[:2] == ['start', '--list']: print(json.dumps({'targets': [{'id': 'auto-claude'}]}))\n"
            "elif args[0] == 'start': print(json.dumps({'sid': row['sid']}))\n"
            "elif args[0] != 'show': print(json.dumps({'sessions': [row]}))\n"
            "elif os.path.exists(%r): print(json.dumps({'items': [{'text': 'RESULT: painted'}]}))\n"
            "else: sys.exit('no app')\n" % (sid, well)
        )
        out, err = self.paihuo("run", "auto-claude", "x", "--timeout", "3", code=4)
        self.assertEqual(out, "")
        self.assertIn("[没取到] 已经结束，但结论没取到（show failed：no app）\n", err)
        label = self.json("run", "auto-claude", "x", "--timeout", "1", code=4)["run"]
        proc, said = self.popen("run", "auto-claude", "x")
        self.soon(lambda: "还在试" in said()[1])
        with open(well, "w"):
            pass
        self.assertEqual(proc.wait(30), 0, said())
        self.assertEqual(said()[0], "painted\n")
        for name in (sid, label):
            self.assertEqual(self.paihuo("wait", name)[0], "painted\n")


class LaterTurnTest(HeldCase):
    """The row of a batch stays as it is, also after another message to that session."""

    def test_both_forms_say_the_same(self):
        said = self.json("run", "acp:echo", "acp:echo", "RESULT: first is good")
        first = said["sessions"][0]["sid"]
        self.assertEqual(self.paihuo("send", first, "RESULT: FAIL second", code=1)[0], "FAIL second\n")
        self.assertEqual(self.paihuo("wait", said["run"])[0].count("  first is good\n"), 2)
        rows = self.json("wait", said["run"])["sessions"]
        self.assertEqual([row["result"] for row in rows], ["first is good"] * 2)
        self.assertEqual(self.json("wait", first, code=1)["sessions"][0]["result"], "FAIL second")

    def test_what_a_running_turn_has_said_so_far(self):
        later = {"exit_code": 0, "found": True, "result": "FAIL not yet", "files": ["/a.png"]}
        for result in ("first", ""):
            self.program(wait=[(200, over(result))], show=[(200, later)])
            [row] = self.json("wait", "run-0123456789ab-1")["sessions"]
            self.assertEqual((row["result"], row["status"], "files" in row), (result, "ok", False))

    def test_a_long_one(self):
        """All of it is gone, and /wait with the sid has only the new one."""
        cut = LONG[:300]
        self.program(wait=[(200, over(cut))], show=[(200, {"found": True, "result": "second"})])
        out, err = self.paihuo("wait", "run-0123456789ab-1")
        self.assertEqual(out, cut + "\n")
        self.assertIn("[注意] 结论太长，只有开头。", err)
        self.assertNotIn("paihuo wait", err)


class CutTest(HeldCase):
    def test_what_is_cut_is_not_given_out_as_whole(self):
        cut = over(LONG[:300])
        for show in ((500, {"error": "internal error"}), (200, b"{"), (200, {"exit_code": 1, "found": False})):
            self.program(start=[(200, cut)], show=[show])
            out, err = self.paihuo("run", "cli:say", "x")
            self.assertEqual(out, LONG[:300] + "\n")
            self.assertIn("[注意] 结论太长，只有开头；完整的：paihuo wait %s\n" % SHORT, err)
            self.assertTrue(self.json("run", "cli:say", "x")["sessions"][0]["truncated"])
        whole = {"found": True, "result": LONG}
        self.program(start=[(200, cut)], show=[(200, whole)])
        self.assertEqual(self.paihuo("run", "cli:say", "x")[0], LONG + "\n")
        self.assertNotIn("truncated", self.json("run", "cli:say", "x")["sessions"][0])

    def test_a_short_one_is_whole_without_the_second_question(self):
        self.program(start=[(200, over("x" * 299))], show=[(500, {})])
        self.assertNotIn("[注意]", self.paihuo("run", "cli:say", "x")[1])
        self.assertNotIn("truncated", self.json("run", "cli:say", "x")["sessions"][0])


class LateTest(HeldCase):
    """--timeout counts for every question, not only for /wait."""

    def test_a_machine_that_is_slow_with_its_conclusion(self):
        self.assertLessEqual(paihuo_tasks.LATE_SEC, 5)
        self.program(start=[(200, over(LONG[:300]))], show=[self.held()])
        seconds, out, err = self.timed("run", "cli:say", "x", "--timeout", "1")
        self.assertLess(seconds, 9)
        self.assertEqual(out, LONG[:300] + "\n")
        self.assertIn("只有开头", err)

    def test_one_slow_machine_does_not_cost_the_others_their_turn(self):
        def rows(*sids):
            return [over(LONG[:300], sid=sid)["sessions"][0] for sid in sids]

        sids = ["slow/" + SID, "slow/" + SID.replace("cli-1", "cli-2"), SID]
        answer = {"sessions": rows(*sids), "counts": {}}
        program = self.program(
            wait=[(200, answer)], show=[(200, {"found": True, "result": LONG}), self.held()]
        )
        began = time.monotonic()
        said = self.json("wait", *sids, "--timeout", "1")
        self.assertLess(time.monotonic() - began, 9)
        self.assertEqual([len(row["result"]) for row in said["sessions"]], [300, 300, len(LONG)])
        self.assertEqual([row.get("truncated") for row in said["sessions"]], [True, True, None])
        self.assertLessEqual(program.seen.count("/show"), 3)

    def test_a_message_that_is_taken_slowly(self):
        """An agent may have to start first. Nobody may send the message twice."""
        self.program(send=[self.held()])
        seconds, out, err = self.timed("send", SID, "x", "--timeout", "1", code=4)
        self.assertLess(seconds, 9)
        self.assertEqual(out, "")
        way = "先看：paihuo wait %s --timeout 1"
        self.assertEqual(err, "时间到了，消息可能已经发出，不要再发一次。%s\n" % (way % SHORT))
        said = self.json("send", SID, "x", "--timeout", "1", code=4)
        self.assertEqual((said["code"], said["hints"]), ("still_running", [way % SID]))


if __name__ == "__main__":
    unittest.main()
