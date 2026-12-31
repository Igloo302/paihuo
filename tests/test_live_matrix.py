"""tests/live_matrix.py with stand-ins: what it tries, what it says, and that it leaves nothing behind.

No real agent runs here. Whether the real ones understand its words, only a run by hand can tell.
"""

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import unittest

from tests.harness import ROOT
from tests.live_matrix import Paihuo, Stop, look
from tests.test_nodes import Machine, until

SCRIPT = os.path.join(ROOT, "tests", "live_matrix.py")
LIMIT = 120  # Seconds. Only a test that fails ever waits this long.
# It reads the words of the task as an agent does, and has a character: argv is the character, the
# file of the key, the port, a file for its comings and goings, the log of its paihuo, and the task.
# "tired", "moody" and "stuck" do their first task well, and not the one that another agent gives them.
AGENT = r'''
import atexit, json, os, re, subprocess, sys, time
sys.path.insert(0, %r)
from tests.stub_worker import Paihuo

nature, key_file, port, diary, log, text = sys.argv[1:]

def note(sign):
    with open(diary, "a") as fh:
        fh.write(sign + nature + "\n")

def count(path, words):
    with open(path) as fh:
        return fh.read().count(words)

note("+")
atexit.register(note, "-")
is_second = count(diary, "+" + nature + "\n") > 1
answer = re.search(r"RESULT: (OK \w+)", text).group(1)
command = re.search(r"^cd / && .*", text, re.M)
fields = re.search(r"\{.*\}", text)
with open(key_file) as fh:
    key = fh.read()
if is_second and nature == "moody":
    seen, began = count(log, '"GET /sessions '), time.monotonic()
    # The second list from now on was asked for after this task had begun, so it is in there.
    while count(log, '"GET /sessions ') < seen + 2 and time.monotonic() < began + 60:
        time.sleep(0.02)
if nature == "slow" or is_second and nature == "stuck":
    time.sleep(120)
elif nature == "broken" or is_second and nature == "tired":
    sys.exit("no credit left")
elif nature == "talker":
    sys.exit("tried" + 8 * (" Bearer " + key))  # paihuo cuts a reason after 300 characters.
elif nature == "stranger":
    sys.exit("401 invalid x-api-key: sk-made-up-by-this-test")
elif nature == "parrot":
    print("Error 400: the model does not answer '%%s'" %% text)
    sys.exit()
elif is_second and nature == "moody":
    answer = "it is raining"
elif nature == "silent":
    answer = None
elif nature == "wrong":
    answer = "OK then"
elif nature == "leaky":
    answer = "x" * 180 + " " + key  # A reason is cut after 200 characters.
elif nature == "lazy":
    pass
elif fields and nature == "hasty":
    Paihuo(int(port), key).ask("mcp", "start", **json.loads(fields.group()))
elif fields and nature == "astray":
    paihuo, order = Paihuo(int(port), key), dict(json.loads(fields.group()), text="RESULT: OK another")
    paihuo.finish("mcp", paihuo.ask("mcp", "start", **order)[1]["sid"])
elif command:
    done = subprocess.run(["/bin/sh", "-c", command.group()], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    answer = done.stdout.decode().strip() or "FAIL " + done.stderr.decode().strip().splitlines()[-1]
elif fields:
    paihuo = Paihuo(int(port), key)
    refused, said = paihuo.ask("mcp", "start", **json.loads(fields.group()))
    answer = "FAIL " + said["error"] if refused else paihuo.finish("mcp", said["sid"])[1]
    if nature == "vague":
        answer = "FAIL it was not possible"
print("I have read it." if answer is None else "RESULT: " + answer)
''' % ROOT
NATURES = ("good", "kind", "broken", "silent", "wrong", "leaky", "talker", "stranger", "parrot", "lazy", "hasty")
NATURES += ("astray", "vague", "tired", "moody", "stuck", "slow")


def agents(machine, diary, *natures):
    """These agents as `cli:` targets of a machine."""
    rest = [machine.path("api-key.txt"), str(machine.port), diary, os.path.join(machine.base, "stderr.txt"), "{prompt}"]
    agent = {"cmd": sys.executable, "extract": "last-line"}
    return [dict(agent, name=name, args=[machine.path("agent.py"), name] + rest) for name in natures]


class LiveTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.machine = machine = Machine("live")
        cls.addClassCleanup(machine.close)
        cls.diary = machine.path("diary")
        cls.far = Machine("far")  # It never starts: its name and key are enough.
        cls.addClassCleanup(cls.far.close)
        machine.write("agent.py", AGENT)
        os.mkdir(machine.path("examples"))
        shutil.copy(os.path.join(ROOT, "examples", "mock_acp.py"), machine.path("examples"))
        rows = agents(machine, cls.diary, *NATURES)
        rows.append({"name": "missing", "cmd": "/nonexistent/agent", "args": ["{prompt}"], "extract": "last-line"})
        machine.write("cli-targets.json", json.dumps(rows))
        acps = [{"name": name, "cmd": sys.executable, "args": ["-c", "pass"]} for name in ("mock", "may", "asks")]
        rights = ("work", "work", "readonly")
        machine.write("acp-targets.json", json.dumps([dict(row, permission=p) for row, p in zip(acps, rights)]))
        machine.start()

    def setUp(self):
        with open(self.diary, "w"):
            pass
        self.before = self.started()

    def started(self):
        """The sids of all sessions that there ever were."""
        try:
            return set(json.loads(self.machine.read("registry.json"))["sessions"])
        except FileNotFoundError:
            return set()

    def command(self, *options):
        return [sys.executable, SCRIPT, "--dir", self.machine.dir, "--port", str(self.machine.port)] + list(options)

    def run_it(self, *options):
        """(exit code, what is on stdout, what is on stderr)"""
        env = dict(os.environ, HOME=self.machine.home)
        done = subprocess.run(self.command(*options), env=env, capture_output=True, text=True, timeout=LIMIT)
        for said in (done.stdout, done.stderr):
            self.assertNotIn(self.machine.key[:8], said)
            self.assertNotIn("Traceback", said)
        return done.returncode, done.stdout, done.stderr

    def report(self, *options):
        """(exit code, the report, its rows by source and target)"""
        code, said, _more = self.run_it("--json", *options)
        report = json.loads(said)
        self.assertEqual(said.count("\n"), 1)
        rows = {(row["source"], row["target"]): row for row in report["rows"]}
        self.assertEqual(len(rows), len(report["rows"]))
        # Whatever it tells, it has sent no more than it said, and none of its sessions is left.
        self.assertEqual(report["sent"], len(self.started() - self.before))
        self.assertLessEqual(report["sent"], report["tasks"])
        self.assertLessEqual(self.most_at_once(), 2)
        self.assertEqual(self.open_sessions(), [])
        return code, report, rows

    def most_at_once(self):
        running = [0]
        with open(self.diary) as fh:
            for line in fh:
                running.append(running[-1] + (1 if line[0] == "+" else -1))
        return max(running)

    def open_sessions(self, machine=None):
        answer = (machine or self.machine).call("GET", "/sessions")[1]
        return json.loads(answer["stdout"])["sessions"]

    def test_a_dry_run_sends_nothing(self):
        code, report, rows = self.report("--dry-run")
        self.assertEqual((code, report["ok"], report["dry_run"], report["sent"]), (0, True, True, 0))
        alone = [row for row in report["rows"] if row["status"] == "planned" and row["source"] == "paihuo"]
        self.assertEqual({row["target"] for row in alone}, {"cli:" + n for n in NATURES} | {"acp:may", "acp:asks"})
        # The one that may work without asking gives a task to the next. A pair is two tasks.
        pairs = [key for key, row in rows.items() if row["status"] == "planned" and key[0] != "paihuo"]
        self.assertEqual([giver for giver, _taker in pairs], ["acp:may"])
        self.assertEqual(report["tasks"], len(alone) + 2)
        # What is not ready is there too, and says why.
        self.assertEqual(rows["paihuo", "cli:missing"]["code"], "not_installed")
        self.assertIn("/nonexistent/agent", rows["paihuo", "cli:missing"]["reason"])
        self.assertEqual(rows["paihuo", "acp:mock"]["code"], "stand_in")

        code, said, _more = self.run_it("--dry-run")
        self.assertEqual(code, 0)
        self.assertIn("would send up to %d tasks" % report["tasks"], said)
        self.assertRegex(said, r"(?m)^paihuo +cli:good +planned")
        self.assertRegex(said, r"(?m)^paihuo +cli:missing +skipped .*not_installed")
        self.assertEqual(self.started(), self.before)

    def test_each_target_alone(self):
        names = ("good", "broken", "silent", "wrong", "leaky", "talker", "stranger", "parrot", "missing")
        targets = ",".join("cli:" + name for name in names)
        code, report, rows = self.report("--targets", targets)
        self.assertEqual((code, report["ok"], report["tasks"], report["sent"]), (1, False, 8, 8))
        self.assertEqual((report["passed"], report["failed"], report["skipped"]), (1, 7, 1))
        self.assertEqual({key[1] for key in rows}, {"cli:" + name for name in names})
        found = {name: rows["paihuo", "cli:" + name] for name in names}
        self.assertEqual((found["good"]["status"], found["good"]["exit_code"]), ("passed", 0))
        self.assertGreaterEqual(found["good"]["seconds"], 0)
        self.assertEqual((found["broken"]["code"], found["broken"]["exit_code"]), ("task_failed", 1))
        self.assertIn("no credit left", found["broken"]["reason"])
        self.assertEqual(found["silent"]["code"], "wrong_answer")
        self.assertIn("I have read it.", found["silent"]["reason"])
        self.assertEqual(found["wrong"]["code"], "wrong_answer")
        self.assertTrue(found["leaky"]["reason"].endswith("xxx [key]"), found["leaky"])
        self.assertTrue(found["talker"]["reason"].endswith("tried" + 7 * " Bearer [key]"), found["talker"])
        self.assertTrue(found["stranger"]["reason"].endswith("401 invalid x-api-key: [key]"), found["stranger"])
        self.assertEqual(found["parrot"]["code"], "wrong_answer")  # The question has all the words of the answer.
        self.assertEqual(found["missing"]["status"], "skipped")

    def test_the_table_and_what_it_says_first(self):
        code, said, more = self.run_it("--targets", "cli:good,cli:wrong")
        self.assertEqual(code, 1)
        first, *_rest, last = said.splitlines()
        self.assertIn("sends up to 2 tasks: 2 targets alone", first)
        self.assertRegex(said, r"(?m)^paihuo +cli:good +passed +\d+\.\d +0")
        self.assertRegex(said, r"(?m)^paihuo +cli:wrong +failed +\d+\.\d +0 +wrong_answer +OK then")
        self.assertEqual(last, "1 passed, 1 failed, 0 skipped; 2 tasks sent")
        self.assertIn("cli:good", more)  # It tells of each one as soon as it is over.

    def test_no_piece_of_a_key_is_shown(self):
        key, shown = self.machine.key, Paihuo(self.machine.dir, self.machine.port).shown
        for text, expected in (
            ("it is %s, so" % key, "it is [key], so"),
            ("cut at its end: " + key[:9], "cut at its end: [key]"),
            (key[9:] + " was cut at its beginning", "[key] was cut at its beginning"),
            ("Bearer made/up+by=this.test", "Bearer [key]"),
            ("the task-oriented sk- and " + key[:2], "the task-oriented sk- and " + key[:2]),
        ):
            with self.subTest(expected=expected):
                self.assertEqual(shown(text), expected)

    def test_one_agent_gives_a_task_to_another(self):
        for by in ("http", "mcp"):
            with self.subTest(by=by):
                self.setUp()
                options = ("--targets", "cli:good,cli:kind", "--from", "cli:good", "--by", by)
                code, report, rows = self.report(*options)
                self.assertEqual(rows["cli:good", "cli:kind"]["status"], "passed", rows)
                self.assertEqual((code, report["tasks"], report["sent"]), (0, 4, 4))

    def test_the_other_agent_may_be_on_another_machine(self):
        box = Machine("box")
        self.addCleanup(box.close)
        box.write("agent.py", AGENT)
        box.write("cli-targets.json", json.dumps(agents(box, self.diary, "kind")))
        box.start()
        self.machine.nodes({"name": "box", "url": box.url, "token_file": box.path("api-key.txt")})
        self.addCleanup(self.machine.nodes)
        code, report, rows = self.report("--targets", "cli:good,box/cli:kind", "--from", "cli:good")
        self.assertEqual(rows["cli:good", "box/cli:kind"]["status"], "passed", rows)
        self.assertEqual((code, report["tasks"], report["sent"]), (0, 4, 4))
        self.assertEqual(self.open_sessions(box), [])

    def test_the_other_agent_does_not_do_its_task(self):
        # Either it was seen at work, or the giver repeats its words.
        for by, giver, taker, expected, words in (
            ("mcp", "cli:vague", "cli:moody", "wrong_answer", "it is raining"),
            ("http", "cli:good", "cli:tired", "task_failed", "no credit left"),
        ):
            with self.subTest(taker=taker):
                self.setUp()
                options = ("--targets", giver + "," + taker, "--from", giver, "--by", by)
                _code, report, rows = self.report(*options)
                row = rows[giver, taker]
                self.assertEqual((row["status"], row["code"], row["exit_code"]), ("failed", expected, 0), row)
                self.assertRegex(row["reason"], "^%s: .*%s$" % (taker, words))
                self.assertEqual((report["passed"], report["sent"]), (2, 4))

    def test_one_that_does_not_wait_knows_no_answer(self):
        """It says the right word all the same: it is in the task that it was to give away."""
        _code, report, rows = self.report("--targets", "cli:hasty,cli:stuck", "--from", "cli:hasty", "--by", "mcp")
        row = rows["cli:hasty", "cli:stuck"]
        self.assertEqual((row["status"], row["code"]), ("failed", "not_over"), row)
        self.assertEqual((report["passed"], report["sent"]), (2, 4))

    def test_the_work_of_somebody_else_stays(self):
        options = ("--json", "--targets", "cli:astray,cli:good", "--from", "cli:astray", "--by", "mcp")
        report = json.loads(self.run_it(*options)[1])
        [row] = [row for row in report["rows"] if row["source"] == "cli:astray"]
        [other] = self.open_sessions()
        self.machine.call("POST", "/archive", {"sid": other["sid"]})
        self.assertEqual((row["code"], other["result"], report["sent"]), ("not_given", "OK another", 3))
        self.assertIn(Paihuo(self.machine.dir, self.machine.port).shown(other["sid"]), row["reason"])

    def test_one_that_only_says_so_has_given_no_task(self):
        code, report, rows = self.report("--targets", "cli:lazy,cli:good", "--from", "cli:lazy")
        row = rows["cli:lazy", "cli:good"]
        self.assertEqual((code, row["status"], row["code"]), (1, "failed", "not_given"), row)
        self.assertEqual((report["tasks"], report["sent"]), (4, 3))

    def test_no_pair_with_one_that_does_not_even_work_alone(self):
        _code, report, rows = self.report("--targets", "cli:good,cli:broken", "--from", "cli:good")
        row = rows["cli:good", "cli:broken"]
        self.assertEqual((row["status"], row["code"]), ("skipped", "not_alone"))
        self.assertEqual(report["sent"], 2)

    def test_a_target_that_does_not_end_is_stopped(self):
        code, _report, rows = self.report("--targets", "cli:slow", "--timeout", "1")
        row = rows["paihuo", "cli:slow"]
        self.assertEqual((code, row["status"], row["code"]), (1, "failed", "timed_out"))

    def test_after_ctrl_c_nothing_goes_on(self):
        env = dict(os.environ, HOME=self.machine.home)
        streams = {"stdout": subprocess.DEVNULL, "stderr": subprocess.PIPE}
        # Python ignores Ctrl-C if whoever starts it does.
        ready = "signal.signal(signal.SIGINT, signal.default_int_handler); os.execv(sys.argv[1], sys.argv[1:])"
        command = [sys.executable, "-c", "import os, signal, sys; " + ready]
        command += self.command("--targets", "cli:slow", "--json")
        with subprocess.Popen(command, env=env, start_new_session=True, **streams) as proc:
            try:
                until(lambda: os.path.getsize(self.diary) or proc.poll() is not None)
                proc.send_signal(signal.SIGINT)
                said = proc.communicate(timeout=LIMIT)[1].decode()
            finally:
                proc.kill()
        self.assertEqual(proc.returncode, 130, said)
        self.assertIn("ending what runs", said)
        self.assertEqual(self.open_sessions(), [])
        [sid] = self.started() - self.before
        self.assertEqual(self.machine.call("GET", "/wait?timeout=1&sid=" + sid)[1]["timed_out"], False)

    def test_what_is_left_out_and_why(self):
        node = {"name": "far", "url": self.far.url, "token_file": self.far.path("api-key.txt")}
        self.machine.nodes(node)
        self.addCleanup(self.machine.nodes)
        _code, _report, rows = self.report("--dry-run")
        self.assertEqual(rows["paihuo", "node:far"]["code"], "error")
        code, _report, rows = self.report("--dry-run", "--targets", "acp:mock", "--pairs", "0")
        self.assertEqual((code, list(rows)), (0, [("paihuo", "acp:mock")]))

        listed = [{"id": name, "tier": "standard"} for name in ("cli:one", "box/cli:one", "cli:two")]
        listed.append({"id": "gemini:web", "tier": "experimental"})
        scanned = [{"id": name, "kind": "cli", "status": "ready", "detail": ""} for name in ("cli:one", "cli:three")]
        scanned.append({"id": "cli:two", "kind": "cli", "status": "needs_login", "detail": "log in"})
        ready, left_out = look(listed, scanned, set())
        codes = {row["target"]: row["code"] for row in left_out}
        expected = {"box/cli:one": "other_machine", "gemini:web": "experimental"}
        expected.update({"cli:two": "needs_login", "cli:three": "not_offered"})
        self.assertEqual((ready, codes), (["cli:one"], expected))
        ready, left_out = look(listed, scanned, {"box/cli:one", "gemini:web", "cli:two"})
        self.assertEqual((ready, [row["target"] for row in left_out]), (["box/cli:one", "gemini:web"], ["cli:two"]))
        with self.assertRaises(Stop):
            look(listed, scanned, {"cli:four"})

    def test_wrong_words_send_nothing(self):
        for options, words in (
            (("--targets", "cli:nobody"), "cli:nobody"),
            (("--targets", "cli:good", "--from", "cli:nobody"), "cli:nobody"),
            (("--targets", ""), "targets"),  # Such as an empty variable. It does not mean all of them.
            (("--targets", "cli:good", "--from", " ,"), "from"),
            (("--from", "box/cli:good"), "box/cli:good"),
            (("--timeout", "0"), "timeout"),
            (("--pairs", "-1"), "pairs"),
            (("--by", "post"), "post"),
        ):
            with self.subTest(options=options):
                code, _said, more = self.run_it(*options)
                self.assertEqual(code, 2, more)
                self.assertIn(words, more)
        self.assertEqual(self.started(), self.before)

    def test_without_a_paihuo_that_runs(self):
        env = dict(os.environ, HOME=self.machine.home)
        for more in ((), ("--json",)):
            command = [sys.executable, SCRIPT, "--dir", self.far.dir, "--port", str(self.far.port)]
            done = subprocess.run(command + list(more), env=env, capture_output=True, text=True, timeout=LIMIT)
            self.assertEqual(done.returncode, 3, done.stderr)
            self.assertIn("paihuo does not run in " + self.far.dir, done.stdout if more else done.stderr)
            self.assertFalse(re.search("Traceback|" + self.far.key, done.stdout + done.stderr))


if __name__ == "__main__":
    unittest.main()
