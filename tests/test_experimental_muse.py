"""experimental/muse: the plugin through a real paihuo, against tests/stub_muse_client.

Nobody talks to Muse here, and HOME is a throwaway folder: a real pairing of this
computer is never found. What the real muse-client and Muse do, no test shows.
"""

import functools
import json
import os
import pty
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.harness import ROOT, PluginCase, is_running

SOURCE = os.path.join(ROOT, "experimental", "muse")
STAND_IN = os.path.join(ROOT, "tests", "stub_muse_client")
PAIRING = "Library/Application Support/MuseGadgetPair"
TARGET = "muse:gadget"
DONE = "waiting_for_input"
SECRET = "mgst_made-up"  # In what the stand-in says and nobody may see.
WAITS = {"WAKE_MS": 1500, "WAKE_GAP_MS": 200, "RETRY_MS": 50, "QUIET_MS": 400}
FAILED = "FAIL acp error -32000: "
SAFE = ". Nothing was sent"
GOES_ON = (
    "the connection to Muse broke after the task had arrived. Muse goes on with it, and the "
    "answer will be in the Muse app. Do not send the task again"
)
UNSURE = (
    "Muse did not confirm the task (%s), so it may have arrived. Look in the Muse app before "
    "you send it again"
)
APPROVAL = (
    "FAIL needs_approval: Muse waits for your decision. Open the Muse app, decide there, then "
    "go on with /send"
)
QUESTION = (
    "FAIL needs_input: Muse shows a card. Answer it in the Muse app, or in words with /send"
)
ALLOW = 'Sending to Muse needs work permission: write "permission": "work" for muse in plugins.json'


@functools.lru_cache(None)
def why_not():
    """Why the plugin cannot run on this computer, or None."""
    node = shutil.which("node")
    if not node:
        return "there is no node"
    with tempfile.TemporaryDirectory() as home:  # Some look there for their version.
        done = subprocess.run(
            [node, "-p", "typeof require('tls').setDefaultCACertificates"],
            env={"PATH": os.environ["PATH"], "HOME": home},
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    if done.stdout.strip() != b"function":
        return "node is older than 22.19 or 24.5"
    return None


def read(*path):
    with open(os.path.join(*path), encoding="utf-8") as fh:
        return fh.read()


def README():
    """Its Chinese and its English half."""
    return read(SOURCE, "README.md").split("\n---\n")


def write(text, *path):
    with open(os.path.join(*path), "w", encoding="utf-8") as fh:
        fh.write(text)


def event(name, after_ms=5, **payload):
    return [after_ms, name, payload]


def task(status, task_id="t1", agent="a", **more):
    """What Muse says about a task; the agent `a` has the main one."""
    ids = {"task_id": task_id, "agent_id": agent, "root_agent_id": "a"}
    return event("task.status", status=status, **dict(ids, **more))


def works(code="working", **more):
    text = SECRET + ": what Muse is at"
    return event("agent.status", activity_code=code, activity_text=text, **more)


def says(text, message_id="r1", **more):
    return event("delta.message_done", message_id=message_id, content=text, **more)


OURS = event("message.user", message_id="$OWN", role="user")  # Our own message.
THEIRS = event("message.user", message_id="of-somebody", role="user")
CARD = event("delta.presentation", id="c1", kind="browser task!")
SHOWN = "[Muse shows a card in the Muse app: %s]"


def turn(*events):
    return [OURS, task("running")] + list(events)


def answer(text, message_id="r1", task_id="t1"):
    begins = event("delta.text_append", message_id=message_id, text=text[:4])
    ends = says(text, message_id), task("completed", task_id)
    return [OURS, task("running", task_id), works(), begins] + list(ends)


class FilesTest(unittest.TestCase):
    """What needs no node."""

    def test_the_folder_has_what_it_names(self):
        files = "README.md muse.mjs package-lock.json package.json plugin.json plugin.mjs setup.mjs"
        found = sorted(os.listdir(SOURCE))
        self.assertEqual(found, files.split(), "node_modules/ belongs in the installed copy")
        manifest = json.loads(read(SOURCE, "plugin.json"))
        self.assertEqual([manifest["cmd"]] + manifest["args"], ["node", "plugin.mjs"])
        self.assertEqual(manifest["concurrent"], 1)
        for field in ("accepts", "env", "files"):
            self.assertNotIn(field, manifest)

    def test_the_versions_are_fixed(self):
        """npm takes the same bytes everywhere, or none."""
        package = json.loads(read(SOURCE, "package.json"))
        lock = json.loads(read(SOURCE, "package-lock.json"))["packages"]
        root = lock.pop("")
        for field in ("name", "version", "license", "engines", "dependencies"):
            self.assertEqual(root[field], package[field])
        self.assertEqual(package["dependencies"], {"muse-client": "0.5.0"})
        self.assertNotIn("scripts", package)
        wanted = {"node_modules/muse-client": "0.5.0", "node_modules/ws": "8.23.4"}
        self.assertEqual({path: row["version"] for path, row in lock.items()}, wanted)
        for path, row in lock.items():
            name = path.partition("/")[2]
            place = "https://registry.npmjs.org/%s/-/%s-%s.tgz" % (name, name, row["version"])
            self.assertEqual(row["resolved"], place)
            self.assertRegex(row["integrity"], r"^sha512-[A-Za-z0-9+/]{86}==$")
            self.assertNotIn("hasInstallScript", row)

    def test_what_the_other_tests_change_or_cannot_see(self):
        """The waits are shorter there, and Node may no longer have one of the two roots."""
        code = read(SOURCE, "muse.mjs")
        waits = dict(re.findall(r"^const (\w+_MS) = ([\d_]+)", code, re.M))
        shipped = {"WAKE_MS": "120_000", "WAKE_GAP_MS": "30_000"}  # The latter is Meta's limit.
        self.assertEqual(waits, dict(shipped, RETRY_MS="3_000", QUIET_MS="10_000"))
        self.assertEqual(set(waits), set(WAITS))
        for half, words in zip(README(), ("\u4e24\u5206\u949f", "two minutes")):
            self.assertIn(words, half)
        keys = {  # From linux/src/musegadget/tls.py of the official SDK.
            "8d417db2dd8bf5e3084d1e3f196d583849d81bdd4c00c70b9d39369e96b8c782",
            "bd153ed7b0434f6886b17bce8bbe84ed340c7132d702a8f4fa318f756ecbd6f3",
        }
        self.assertEqual(set(re.findall(r"'([0-9a-f]{64})'", code)), keys)

    def test_the_readme_says_what_the_code_asks_for(self):
        code, setup = read(SOURCE, "muse.mjs"), read(SOURCE, "setup.mjs")
        commands = re.findall(r"^  async (\w+)\(\) \{$", setup, re.M)
        self.assertEqual(commands, ["pair", "check", "unpair"])
        halves = README()
        self.assertEqual(len(halves), 2)
        folder = "join(homedir(), 'Library', 'Application Support', 'MuseGadgetPair')"
        self.assertIn(folder, code)
        versions = re.search(r"needs Node (\S+), (\S+) or newer", code).groups()
        engines = json.loads(read(SOURCE, "package.json"))["engines"]["node"]
        self.assertEqual(engines, "^%s.0 || >=%s.0" % versions)
        blocks = []
        for half in halves:
            for command in commands:
                self.assertIn("setup.mjs " + command, half)
            needed = "~/" + PAIRING, "npm ci --ignore-scripts", "pair.lock", "hatch-api.meta.ai"
            for words in versions + needed:
                self.assertIn(words, half)
            # The last command to undo it is in the folder that goes last.
            undo = half.strip().split("\n")[-1]
            self.assertLess(undo.index("setup.mjs unpair"), undo.index("~/.paihuo/plugins/muse"))
            blocks.append(re.findall(r"```\w+\n(.*?)```", half, re.S))
        self.assertEqual(*blocks)


class MuseCase(PluginCase):
    """The plugin with the stand-in in its node_modules/, paired and enabled."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        if why_not():
            raise unittest.SkipTest(why_not())

    def setUp(self):
        super().setUp()
        self.mod.ACP_CANCEL_WAIT_SEC = 3  # As in paihuo.
        self.home = os.path.join(self.dir, "home")
        os.mkdir(self.home)
        env = mock.patch.dict(os.environ, HOME=self.home)
        env.start()
        self.addCleanup(env.stop)
        self.assertEqual(self.mod.plugin_env([])["HOME"], self.home)
        self.copy()
        self.pair()
        self.enable("muse")

    def copy(self, **waits):
        """Install the plugin again, with short waits and without npm."""
        self.folder = os.path.join(self.dir, "plugins", "muse")
        shutil.rmtree(self.folder, True)
        left_out = shutil.ignore_patterns("node_modules")
        shutil.copytree(SOURCE, self.folder, ignore=left_out)
        self.client = os.path.join(self.folder, "node_modules", "muse-client")
        shutil.copytree(STAND_IN, self.client)
        self.assertIn("A stand-in", read(self.client, "dist", "index.mjs"))
        text = read(self.folder, "muse.mjs")
        for name, ms in dict(WAITS, **waits).items():
            line = r"^const %s = [\d_]+" % name
            text, count = re.subn(line, "const %s = %d" % (name, ms), text, flags=re.M)
            self.assertEqual(count, 1, name)
        write(text, self.folder, "muse.mjs")

    def pair(self, text="{}"):
        os.makedirs(os.path.join(self.home, PAIRING), exist_ok=True)
        write(text, self.home, PAIRING, "pairing.json")

    def scene(self, *turns, **rest):
        """What the stand-in plays: the events of each turn, and what goes wrong."""
        write(json.dumps(dict(rest, turns=turns)), self.home, "scene.json")
        write("", self.home, "heard.txt")

    def heard(self, *kinds):
        """What the stand-in was asked. With kinds, only the rows of these."""
        lines = read(self.home, "heard.txt").split("\n")[:-1]  # Not at U+2028.
        rows = [json.loads(line) for line in lines]
        return [row for row in rows if not kinds or row[0] in kinds]

    def calls(self):
        """The same, only the names, and without what follows from CONNECT."""
        return [row[0] for row in self.heard() if row[0] != "CONNECTED"]

    def post(self, route, sid, **fields):
        return self.call("POST", route, dict({"sid": sid}, **fields))

    def send(self, sid, text="go on"):
        reply = self.post("/send", sid, text=text)
        self.assertEqual(reply[0], 200, reply)

    def ends(self, sid):
        """(activity, result, text) once the turn is over."""
        activity = self.wait(sid, 25)
        return activity, self.result(sid)["result"], self.show(sid)["markdown"]

    def play(self, *turns, **rest):
        """How one new task ends."""
        self.scene(*turns, **rest)
        self.sid = self.start(TARGET)
        return self.ends(self.sid)

    def assert_fails(self, words, text="", sent=1):
        """The last play() ended with this error, and the task went `sent` times."""
        self.assertEqual(self.ends(self.sid), ("failed", FAILED + words, text))
        self.assertEqual(len(self.heard("SEND")), sent)
        self.assertEqual(len(self.heard("CLOSE")), len(self.heard("CONNECTED")))

    def log(self, sid=None):
        return read(self.dir, "logs", (sid or self.sid) + ".stderr.log")

    def refused(self):
        """The reason of a /start that fails with 502 and leaves nothing behind."""
        status, payload = self.try_start(TARGET)
        self.assertEqual((status, payload["error"]), (502, "acp start failed"), payload)
        self.assertEqual(self.mod.ACP_LIVE, {})
        return payload["stderr"]


class TurnTest(MuseCase):
    def test_a_task_and_its_answer(self):
        self.scene(answer("Four.\nRESULT: 4"))
        sid = self.start(TARGET, text='say "hi"\nin two lines')
        self.assertRegex(sid, "^acp-")
        self.assertEqual(self.ends(sid), (DONE, "4", "Four.\nRESULT: 4"))
        # A new chat begins with its message, so Muse does not know it before.
        calls = ["CONNECT", "SUBSCRIBE", "SEND", "SUBSCRIBE", "CLOSE"]
        self.assertEqual(self.calls(), calls)
        self.assertEqual(self.heard("SUBSCRIBE"), [["SUBSCRIBE", False], ["SUBSCRIBE", True]])
        [[_kind, text, chat]] = self.heard("SEND")
        self.assertEqual(text, 'say "hi"\nin two lines')
        self.assertRegex(chat, r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$")

    def test_what_the_target_does_not_use(self):
        self.scene(answer("fine"))
        body = {"model": "x", "folder": self.dir, "effort": "high"}
        status, payload = self.try_start(TARGET, **body)
        self.assertEqual((status, payload["ignored"]), (200, ["folder", "model", "effort"]))
        self.assertEqual(self.ends(payload["sid"])[0], DONE)

    def test_a_text_with_other_ends_of_lines(self):
        """For Node's own reader of lines, U+2028 ends a line, and the task would be cut."""
        text = "one\u2028two\u2029three\r\nfour\x85 \U0001f600"
        self.scene(answer(text + "\nRESULT: ok"))
        sid = self.start(TARGET, text=text)
        self.assertEqual(self.ends(sid)[1], "ok")
        self.assertEqual(self.heard("SEND")[0][1], text)

    def test_an_empty_task_does_not_go(self):
        self.scene()
        self.sid = self.start(TARGET, text=" \n")
        self.assert_fails("the task is empty", sent=0)
        self.assertEqual(self.heard(), [])

    def test_a_long_answer_arrives_whole(self):
        text = "y\u4e8c" * 15000 + "\nRESULT: long"  # 60 KB
        self.assertEqual(self.play(answer(text))[:2], (DONE, "long"))
        self.assertEqual(self.mod.read_acp_log(self.sid), text)

    def test_a_long_task_is_no_silence(self):
        self.mod.ACP_TURN_SILENCE_SEC = 1
        late = says("RESULT: at last", after_ms=2500)
        self.assertEqual(self.play(turn(works(), late, task("completed")))[1], "at last")

    def test_one_task_at_a_time(self):
        """This also stops Muse from giving its own task to itself."""
        self.scene(turn(works()))
        self.start(TARGET)
        busy = 429, {"error": "muse concurrency limit"}
        self.assertEqual(self.try_start(TARGET), busy)

    def test_an_idle_session_gives_way(self):
        self.scene(answer("RESULT: one"), answer("RESULT: two", "r2", "t2"))
        first = self.start(TARGET)
        self.assertEqual(self.ends(first)[1], "one")
        self.scene(answer("RESULT: other"))
        self.assertEqual(self.ends(self.start(TARGET))[1], "other")
        self.scene(answer("RESULT: back", "r3", "t3"))
        self.send(first)
        self.assertEqual(self.ends(first)[1], "back")


class ChatTest(MuseCase):
    """One session is one side chat."""

    def test_send_goes_on_in_the_same_chat(self):
        first = answer("Four.\nRESULT: 4")
        self.scene(first)
        sid = self.start(TARGET)
        self.assertEqual(self.ends(sid)[1], "4")
        chat = self.heard("SEND")[0][2]
        old = [says("Four.\nRESULT: 4"), CARD, task("completed"), works("needs_approval")]
        again = [OURS, says("Four.\nRESULT: 4"), task("running")]  # Of the first turn.
        self.scene(first, again + answer("Five.\nRESULT: 5", "r2", "t2"), old=old)
        self.send(sid, "and 5?")
        self.assertEqual(self.ends(sid), (DONE, "5", "Five.\nRESULT: 5"))
        # First the ear, then the message: a quick answer would be lost.
        self.assertEqual(self.calls(), ["CONNECT", "SUBSCRIBE", "SEND", "CLOSE"])
        self.assertEqual(self.heard("SEND"), [["SEND", "and 5?", chat]])
        # After a /stop another process goes on.
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.mod.ACP_LIVE, {})
        self.scene(answer("Six.\nRESULT: 6", "r3", "t3"), old=old)
        self.send(sid, "and 6?")
        self.assertEqual(self.ends(sid), (DONE, "6", "Six.\nRESULT: 6"))
        self.assertEqual(self.heard("SEND"), [["SEND", "and 6?", chat]])

    def test_either_id_of_the_acknowledgement_is_our_message(self):
        """Meta's own clients take both. Which one the message carries, nobody has seen yet."""
        ours = event("message.user", message_id="$ALSO", role="user")
        first = [ours] + answer("RESULT: 4")[1:]
        second = [ours] + answer("RESULT: 5", "r2", "t2")[1:]
        third = [ours, THEIRS, says("RESULT: 6", "r3", parent_message_id="$ALSO")]
        self.assertEqual(self.play(first, second, third, two_ids=True)[1], "4")
        for result in ("5", "6"):
            self.send(self.sid)
            self.assertEqual(self.ends(self.sid)[1], result)

    def test_an_earlier_message_that_comes_again(self):
        """Rows may be sent again. One of an earlier turn neither counts nor ends the answer."""
        option = {"widgets": [{"kind": "option"}]}
        first = turn(says("Which color?", **option), task("completed"))
        row = event("message.assistant", message_id="assistant-msg-r1", content="Which?", **option)
        earlier = event("message.user", message_id="$EARLIER", role="user")
        second = [OURS, row, earlier] + answer("Red it is.", "r2", "t2")[1:]
        self.assertEqual(self.play(first, second)[1], QUESTION)
        self.send(self.sid, "Red")
        self.assertEqual(self.ends(self.sid), (DONE, "", "Red it is."))

    def test_a_chat_that_is_gone(self):
        self.assertEqual(self.play(answer("fine"))[0], DONE)
        os.unlink(os.path.join(self.home, "chats.json"))
        self.scene(answer("not for us"))
        self.send(self.sid)
        words = "Muse does not know this chat, or no longer. Start a new task"
        self.assert_fails(words + SAFE, sent=0)

    def test_a_chat_that_never_began_still_can(self):
        self.play(answer("no"), send=413)
        self.assert_fails("Muse did not take the task (HTTP 413)")
        self.scene(answer("RESULT: now"))
        self.send(self.sid)
        self.assertEqual(self.ends(self.sid)[1], "now")

    def test_what_follows_the_message_of_somebody_else_is_not_the_answer(self):
        theirs = [THEIRS, says("not for us", "x1"), CARD, works("needs_approval")]
        mine = [says("mine", "r2"), says("mine, later", "r3", reply_to_message_id="r2")]
        row = event("message.assistant", message_id="assistant-msg-r2", content="still mine")
        late = [THEIRS, row, says("mine too", "r4", parent_message_id="$OWN"), task("completed")]
        ended = self.play([OURS] + theirs + turn() + mine + late)
        self.assertEqual(ended, (DONE, "", "still mine\n\nmine, later\n\nmine too"))
        nameless = event("task.status", status="running")
        theirs = [THEIRS, says("not for us", "x1")]
        ended = self.play([OURS, nameless, says("mine"), works("idle")] + theirs)
        self.assertEqual(ended, (DONE, "", "mine"))

    def test_what_is_of_another_chat(self):
        other = {"session_id": "main"}
        events = [works("needs_approval", **other), dict(THEIRS[2], **other)]
        events = [events[0], [5, "message.user", events[1]], task("interrupted", **other)]
        self.assertEqual(self.play(turn(*events) + answer("RESULT: ours"))[1], "ours")

    def test_an_answer_in_another_chat_is_none(self):
        self.play(answer("not for us"), elsewhere="main")
        words = "muse-client gave up: Muse did not acknowledge the dedicated side chat"
        self.assert_fails(words + ". The answer is in the Muse app")


class EndTest(MuseCase):
    """When a turn is over, and how."""

    def test_an_approval_ends_the_turn_and_nothing_is_approved(self):
        for state in (works("needs_approval"), task("pending_user_confirmation")):
            text = "I have a draft.\nRESULT: ready"
            ended = self.play(turn(says(text), state, says("too late", "r2")))
            self.assertEqual(ended, (DONE, APPROVAL, text + "\nRESULT: " + APPROVAL))
            calls = ["CONNECT", "SUBSCRIBE", "SEND", "SUBSCRIBE", "CLOSE"]
            self.assertEqual(self.calls(), calls)
            self.scene(answer("RESULT: sent", "r9", "t9"))
            self.send(self.sid)
            self.assertEqual(self.ends(self.sid)[1], "sent")

    def test_a_card(self):
        option = says("Which? [[hatch_widget:w1]]", widgets=[{"kind": "option"}])
        ended = self.play(turn(option, task("completed")))
        lines = ["Which?", SHOWN % "option", "RESULT: " + QUESTION]
        self.assertEqual(ended, (DONE, QUESTION, "\n".join(lines)))
        ended = self.play(turn(CARD, CARD, task("completed")))
        lines = [SHOWN % "browsertask", "RESULT: " + QUESTION]
        self.assertEqual(ended, (DONE, QUESTION, "\n".join(lines)))
        ended = self.play(turn(CARD, *answer("Look.\nRESULT: ok")[3:]))
        self.assertEqual(ended, (DONE, "ok", "Look.\nRESULT: ok\n" + SHOWN % "browsertask"))
        cut = says("Look. [[hatch_widget:w")
        self.assertEqual(self.play(turn(cut, task("completed")))[2], "Look.")

    def test_a_card_is_named_however_the_turn_ends(self):
        """Muse may wait for the answer to it, and the person has to learn of that."""
        text = "Which one?\n" + SHOWN % "option"
        asks = turn(works(), says("Which one?", widgets=[{"kind": "option"}]))
        ended = self.play(asks + [works("needs_approval")])
        self.assertEqual(ended, (DONE, APPROVAL, text + "\nRESULT: " + APPROVAL))
        self.play(asks + [event("LOST")])
        self.assert_fails(GOES_ON, text)
        self.play(asks + [task("interrupted")])
        self.assert_fails("Muse stopped working on the task (interrupted)", text)
        self.play(turn(CARD, task("failed")))
        self.assert_fails("Muse reports the task as failed", SHOWN % "browsertask")
        self.enable("muse", timeout=2)
        late = "failed", "FAIL acp turn hard timeout after 2s", text
        self.assertEqual(self.play(asks), late)

    def test_a_task_that_failed(self):
        for status in ("failed", "errored", "cancelled"):
            words = "Muse reports the task as " + status
            text = "I could not."
            ended = self.play(turn(says(text), task(status)))
            whole = text + "\nRESULT: FAIL " + words
            self.assertEqual(ended, (DONE, "FAIL " + words, whole))
            self.play(turn(task(status)))
            self.assert_fails(words)
        ended = self.play(turn(says("RESULT: FAIL no key"), task("failed")))
        self.assertEqual(ended, (DONE, "FAIL no key", "RESULT: FAIL no key"))

    def test_a_task_that_was_interrupted(self):
        for status in ("interrupted", "not_found"):
            half = event("delta.text_append", message_id="r1", text="half")
            self.play(turn(half, task(status), works("idle")))
            self.assert_fails("Muse stopped working on the task (%s)" % status, "half")

    def test_a_new_message_may_interrupt_an_earlier_task(self):
        """As after a /stop, for Muse goes on."""
        for status in ("interrupted", "cancelled", "completed"):
            events = [OURS, task(status, "t0")] + answer("RESULT: ok")[1:]
            self.assertEqual(self.play(events)[1], "ok", status)
            slow = says("RESULT: thought", after_ms=700)
            events = [OURS, task(status, "t0"), works(), slow, works("idle")]
            self.assertEqual(self.play(events)[1], "thought", status)

    def test_the_end_of_an_earlier_task_while_ours_runs(self):
        """Muse has said that ours goes on, so silence does not end the turn either."""
        for status in ("interrupted", "failed", "completed"):
            for text in ([], [says("I will look.")]):
                slow = says("RESULT: found", "r2", after_ms=700)
                events = turn(works(), *text + [task(status, "t0"), slow, task("completed")])
                self.assertEqual(self.play(events)[1], "found", (status, text))
        # Or right after ours.
        late = [task("completed"), task("interrupted", "t0"), says("RESULT: late", after_ms=100)]
        self.assertEqual(self.play(turn(*late))[1], "late")
        # What was approved in the app ends while Muse is at the next message.
        second = [OURS, task("running", "t2"), works(), task("completed", "t1")]
        second += [says("RESULT: sent", "r2", after_ms=700), task("completed", "t2")]
        self.assertEqual(self.play(turn(works("needs_approval")), second)[1], APPROVAL)
        self.send(self.sid)
        self.assertEqual(self.ends(self.sid)[1], "sent")

    def test_an_earlier_task_that_ends_says_nothing_about_ours(self):
        """Ours may still have to begin, so without a text or a card there is no answer yet."""
        slow = says("RESULT: four", after_ms=700)
        self.assertEqual(self.play([task("completed", "t0"), OURS, slow])[1], "four")
        self.assertEqual(self.play([OURS, CARD, task("completed", "t0")])[1], QUESTION)

    def test_a_task_that_begins_before_our_message_shows_up(self):
        """The order in the tests of the official SDK. An interim text is not the answer then."""
        early = [task("running", "t0"), task("interrupted", "t0"), task("running", "t2")]
        slow = says("RESULT: found", "r3", after_ms=3300)  # muse-client waits 3 seconds.
        events = [OURS, says("I will look.", "r2"), slow, task("completed", "t2")]
        self.assertEqual(self.play(answer("RESULT: one"), early + events)[1], "one")
        self.send(self.sid)
        self.assertEqual(self.ends(self.sid)[1], "found")

    def test_what_ran_before_our_message_does_not_hold_the_answer(self):
        """Muse need not say how the task of an earlier or of another message ends."""
        of_the_first = [task("running", "t1"), OURS, says("RESULT: two", "r2")]
        of_nobody = [task("running", "t0"), OURS] + answer("RESULT: three", "r3", "t3")[1:]
        of_somebody = [OURS, THEIRS, task("running", "t9"), OURS, says("RESULT: four", "r4")]
        idle = [task("running", "t8"), OURS, says("RESULT: five", "r5"), works("idle")]
        self.scene(answer("RESULT: one"), of_the_first, of_nobody, of_somebody, idle)
        self.sid = self.start(TARGET)
        self.assertEqual(self.ends(self.sid)[1], "one")
        for result in ("two", "three", "four", "five"):
            self.send(self.sid)
            self.assertEqual(self.ends(self.sid)[1], result)

    def test_a_part_of_the_task_is_not_the_task(self):
        for status in ("failed", "interrupted", "completed"):
            for agent in ("b", None):  # Muse may not say whose part it is.
                part = [task("running", "s1", agent), task(status, "s1", agent)]
                slow = says("all fine", after_ms=700)
                ended = self.play(turn(works(), *part + [slow, task("completed")]))
                self.assertEqual(ended, (DONE, "", "all fine"))
        part = [task("running", "s1", "b"), says("Nearly."), task("completed")]
        rest = [says("RESULT: all", "r2", after_ms=700), task("completed", "s1", "b")]
        self.assertEqual(self.play(turn(*part + rest))[1], "all")

    def test_an_answer_without_a_text(self):
        self.play(turn(task("completed")))
        self.assert_fails("the answer is empty")

    def test_silence_ends_it_only_if_muse_does_not(self):
        """Then "I will look" must not pass for the answer. muse-client waits 3 seconds."""
        self.copy(QUIET_MS=4000)
        first, second = says("I will look."), says("Found.", "r2", after_ms=3300)
        began = time.monotonic()
        ended = self.play([OURS, first, second])
        self.assertEqual(ended, (DONE, "", "I will look.\n\nFound."))
        self.assertGreater(time.monotonic() - began, 7)
        began = time.monotonic()
        self.assertEqual(self.play(answer("RESULT: quick"))[1], "quick")
        named = event("task.status", status="completed", reply_to_message_id="$OWN")
        self.assertEqual(self.play([OURS, says("RESULT: quick"), named])[1], "quick")
        self.assertLess(time.monotonic() - began, 3.5)

    def test_an_end_of_a_task_that_nobody_saw_begin(self):
        """The real order: Muse may say that it begins before it shows our message."""
        events = [task("running", "t2"), OURS, works(), says("RESULT: ok", "r2")]
        self.assertEqual(self.play(answer("one"), events + [task("completed", "t2")])[2], "one")
        self.send(self.sid)
        self.assertEqual(self.ends(self.sid)[1], "ok")
        self.play([OURS, works(), task("failed")])
        self.assert_fails("Muse reports the task as failed")

    def test_a_message_without_an_end(self):
        half = event("delta.text_append", message_id="r1", text="RESULT: ok")
        self.assertEqual(self.play(turn(works(), half, task("completed")))[1], "ok")

    def test_too_many_messages(self):
        many = [says("n", "m%d" % number) for number in range(40)]
        self.play(turn(*many))
        words = "muse-client gave up: Too many messages for one turn. The answer is in the Muse app"
        self.assert_fails(words, "\n\n".join(["n"] * 32))


class ConnectionTest(MuseCase):
    def test_a_muse_that_wakes_up_gets_the_task_once(self):
        ended = self.play(answer("RESULT: awake"), connect=[502, 503, 504, None])
        self.assertEqual(ended[1], "awake")
        self.assertEqual(self.calls()[:3], ["CONNECT", "WAKE", "CONNECT"])
        self.assertEqual([len(self.heard(kind)) for kind in ("CONNECT", "WAKE", "SEND")], [4, 1, 1])

    def test_a_muse_that_stays_asleep(self):
        words = "Muse is asleep and did not wake up. Open the Muse app, wait a few seconds and "
        words += "send the task again" + SAFE
        for wake in (None, 500, "ENOTFOUND"):
            self.play(connect=[502], wake=wake)
            self.assert_fails(words, sent=0)
            at = [row[1] for row in self.heard("WAKE")]
            self.assertIn(len(at), range(2, 9), at)
            for earlier, later in zip(at, at[1:]):
                self.assertGreaterEqual(later - earlier, 195)  # Of 200 ms.
        for wake, headers in ((None, {"Retry-After": "5"}), (429, {})):  # The latter: 60 seconds.
            self.play(connect=[502], wake=wake, wake_headers=headers)
            self.assert_fails(words, sent=0)
            self.assertEqual(len(self.heard("WAKE")), 1)

    def test_who_may_not_wake_it_still_has_a_good_pairing(self):
        for status in (401, 403, 404):
            self.play(connect=[504], wake=status)
            words = "Muse is asleep, and this device may not wake it (HTTP %d); the pairing is "
            words += "still good. Open the Muse app, wait a few seconds and send the task again"
            self.assert_fails(words % status + SAFE, sent=0)
            self.assertEqual(self.calls(), ["CONNECT", "WAKE"])

    def test_a_pairing_that_muse_refuses(self):
        for endpoint in ("/fetch_vms", "/device_token/refresh"):
            self.play(connect=[[401, endpoint]])
            words = "Muse no longer accepts this pairing. Unpair and pair again with setup.mjs"
            self.assert_fails(words + SAFE, sent=0)
            self.assertEqual(self.calls(), ["CONNECT"])

    def test_a_muse_that_cannot_be_reached(self):
        words = "Muse cannot be reached: %s" + SAFE
        for fault, reason, tries in (
            (403, "Muse /v1/noise returned HTTP 403", 1),
            ([404, "/fetch_vms"], "Muse /fetch_vms returned HTTP 404", 1),
            (500, "Muse /v1/noise returned HTTP 500", 3),
            ("ENOTFOUND", "ENOTFOUND", 3),
            ("TIMEOUT", "TimeoutError", 3),
            ("Muse WebSocket connection failed", "Muse WebSocket connection failed", 3),
        ):
            self.play(connect=[fault])
            self.assert_fails(words % reason, sent=0)
            self.assertEqual(self.calls(), ["CONNECT"] * tries)
        self.play(connect=[502, 502, 502, 502, "ENOTFOUND"])  # Awake, and then the net is gone.
        self.assert_fails(words % "ENOTFOUND", sent=0)
        self.assertEqual(len(self.heard("CONNECT")), 7)
        self.play(answer("fine"), subscribe=403)
        reason = "Muse did not open the chat: Muse /chat/subscribe returned HTTP 403"
        self.assert_fails(reason + SAFE, sent=0)

    def test_a_task_goes_at_most_once(self):
        for fault, words in (
            (413, "Muse did not take the task (HTTP 413)"),
            (502, UNSURE % "Muse /chat/stream returned HTTP 502"),
            ("TIMEOUT", UNSURE % "TimeoutError"),
            ("ECONNRESET", UNSURE % "ECONNRESET"),
            ("Muse connection closed", UNSURE % "Muse connection closed"),
        ):
            self.play(answer("no"), send=fault)
            self.assert_fails(words)

    def test_a_connection_that_breaks_after_the_task(self):
        half = event("delta.text_append", message_id="r1", text="half")
        for fault in ("LOST", "ENDED"):
            self.play(turn(half, event(fault)))
            self.assert_fails(GOES_ON, "half")
            self.assertEqual(len(self.heard("CONNECT")), 1)

    def test_a_connection_that_ends_with_the_task(self):
        """Muse has said that the answer is whole, so nothing is broken."""
        for fault in ("LOST", "ENDED"):
            for _ in range(3):
                ended = self.play(answer("Four.\nRESULT: 4") + [event(fault, after_ms=0)])
                self.assertEqual(ended, (DONE, "4", "Four.\nRESULT: 4"))

    def test_no_secret_and_no_text_gets_out(self):
        half = event("delta.text_append", message_id="r1", text="the answer")
        busy = works("x" * 50)
        for fault in ({"connect": ["ENOTFOUND"]}, {"send": "ECONNRESET"}, {}):
            self.play(turn(busy, half, event("LOST")), **fault)
            shown = json.dumps([self.show(self.sid), self.result(self.sid), self.rows()])
            self.assertNotIn(SECRET, shown)
            self.assertNotIn("mgst_", shown + self.log())
        log = "message.user -", "task.status running", "agent.status " + "x" * 40
        lines = ["muse: ours %s\n" % line for line in log + ("delta.text_append -",)]
        self.assertEqual(self.log(), "".join(lines))


class PermissionTest(MuseCase):
    """readonly must not send to Muse; work is unchanged."""

    def test_readonly_refuses_without_sending(self):
        self.enable("muse", permission="readonly")
        self.scene(answer("RESULT: no"))
        self.sid = self.start(TARGET, text="go")
        activity, result, shown = self.ends(self.sid)
        self.assertEqual(activity, "failed")
        self.assertIn(ALLOW, FAILED + result + shown)
        self.assertEqual(self.heard(), [])

    def test_work_still_sends(self):
        self.enable("muse", permission="work")
        self.scene(answer("RESULT: ok"))
        sid = self.start(TARGET, text="go")
        self.assertEqual(self.ends(sid)[1], "ok")
        self.assertEqual(len(self.heard("SEND")), 1)


class StopTest(MuseCase):
    def begin(self, **rest):
        """A task that Muse has begun to answer."""
        self.scene(turn(works(), says("so far"), works()), **rest)
        self.sid = self.start(TARGET)
        self.until(lambda: self.log().count("\n") >= 5)
        return self.mod.ACP_LIVE[self.sid].proc

    def assert_ended(self, proc):
        proc.wait(10)
        self.assertEqual(self.calls()[-1], "CLOSE")
        self.assertEqual(len(self.heard("SEND")), 1)
        self.assertFalse(is_running(proc.pid))

    def test_a_stop(self):
        for route in ("/stop", "/archive"):
            proc = self.begin()
            began = time.monotonic()
            self.assertEqual(self.post(route, self.sid)[0], 200)
            self.assertLess(time.monotonic() - began, 2.5)
            self.assertEqual(self.ends(self.sid), ("done", "FAIL stopped", "so far"))
            self.assert_ended(proc)

    def test_a_stop_while_it_connects(self):
        """Nothing is sent, and the connection may finish: it may renew the pairing."""
        self.scene(answer("no"), connect_ms=1000)
        sid = self.start(TARGET)
        self.until(lambda: self.heard("CONNECT"))
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.ends(sid), ("done", "FAIL stopped", ""))
        self.assertEqual(self.calls(), ["CONNECT", "CLOSE"])

    def test_a_stop_before_the_task_goes(self):
        self.scene(answer("no"), subscribe_ms=5000)
        sid = self.start(TARGET)
        self.until(lambda: self.heard("SUBSCRIBE"))
        self.assertEqual(self.post("/stop", sid)[0], 200)
        self.assertEqual(self.ends(sid), ("done", "FAIL stopped", ""))
        self.assertEqual(self.calls(), ["CONNECT", "SUBSCRIBE", "CLOSE"])

    def test_a_stop_while_it_waits(self):
        for rest in ({"connect": [502]}, {"send_ms": 5000}):
            self.copy(WAKE_MS=60000, RETRY_MS=30000)
            self.scene(answer("no"), **rest)
            sid = self.start(TARGET)
            self.until(lambda: self.heard("WAKE", "SEND"))
            began = time.monotonic()
            self.assertEqual(self.post("/stop", sid)[0], 200)
            self.assertLess(time.monotonic() - began, 2.5)
            self.assertEqual(self.ends(sid), ("done", "FAIL stopped", ""))

    def test_the_time_limit(self):
        self.enable("muse", timeout=2)
        proc = self.begin()
        late = "failed", "FAIL acp turn hard timeout after 2s", "so far"
        self.assertEqual(self.ends(self.sid), late)
        self.assert_ended(proc)

    def test_the_end_of_paihuo(self):
        proc = self.begin()
        self.mod.stop_all("paihuo stopped")
        self.assertEqual(self.ends(self.sid)[:2], ("failed", "FAIL paihuo stopped"))
        self.assert_ended(proc)

    def plugin_with_a_task(self):
        """Without a paihuo around it, which would clean up."""
        command = ["node", os.path.join(self.folder, "plugin.mjs")]
        pipes = dict.fromkeys(("stdin", "stdout", "stderr"), subprocess.PIPE)
        proc = subprocess.Popen(command, **pipes)
        self.addCleanup(proc.kill)
        meta = '{"_meta": {"paihuo": {"target": "gadget", "permission": "work"}}}'
        proc.stdin.write(('{"id": 1, "method": "session/new", "params": %s}\n' % meta).encode())
        proc.stdin.flush()
        self.assertIn(b"sessionId", proc.stdout.readline())
        params = {"prompt": [{"type": "text", "text": "hi"}]}
        prompt = {"id": 2, "method": "session/prompt", "params": params}
        proc.stdin.write(json.dumps(prompt).encode() + b"\n")
        proc.stdin.flush()
        return proc

    def test_a_killed_paihuo(self):
        """Nobody cancels anything then, and nobody reads what the plugin says."""
        events = turn(*[works("step%d" % number) for number in range(99)])
        for moment, rest in (("CONNECT", {"connect_ms": 1000}), ("SEND", {})):
            self.scene(events, **rest)
            with self.plugin_with_a_task() as proc:
                self.until(lambda: self.heard(moment))
                proc.stdout.close()
                proc.stderr.close()
                time.sleep(0.05)  # Something is said in the meantime.
                proc.stdin.close()
                self.assertEqual(proc.wait(10), 0)
            # It may renew the pairing while it connects, so that is finished first.
            self.assertEqual(len(self.heard("CONNECTED")), 1)
            self.assertEqual(self.calls()[-1], "CLOSE")

    def test_the_end_of_a_long_answer_is_not_lost(self):
        """Not even if the plugin has to go before anybody has read it."""
        self.scene(turn(*[says("y" * 60000, "r%d" % n) for n in range(4)] + [task("completed")]))
        with self.plugin_with_a_task() as proc:
            self.until(lambda: self.heard("CLOSE"))
            proc.stdin.close()
            time.sleep(0.5)
            last = proc.stdout.read().splitlines()[-1]
        self.assertEqual(json.loads(last)["result"], {"stopReason": "end_turn"})

    def test_a_plugin_that_somebody_ends_has_not_done_its_task(self):
        proc = self.begin()
        os.kill(proc.pid, signal.SIGTERM)
        self.assert_ended(proc)
        self.assert_fails("the plugin was ended", "so far")


class SetupTest(MuseCase):
    """What a person does once, and what they are told until then."""

    def check(self, *more):
        """`paihuo check-plugin`, as the README recommends it."""
        command = [sys.executable, "-B", "paihuo.py", "--check-plugin", "plugins/muse"]
        done = subprocess.run(
            command + list(more),
            cwd=self.dir,
            env=dict(os.environ, PAIHUO_PORT="0"),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=90,
        )
        return done.returncode, done.stdout.decode("utf-8")

    def assert_missing(self, words):
        """/start and check-plugin say the same."""
        self.assertIn("acp error -32000: " + words, self.refused())
        code, said = self.check()
        self.assertEqual(code, 1, said)
        self.assertIn(words, said)

    def test_what_is_missing(self):
        self.scene()
        setup = 'node "%s"' % os.path.join(self.folder, "setup.mjs")
        self.pair("not JSON")
        words = "the pairing cannot be read. Run: %s unpair, then %s pair" % (setup, setup)
        self.assert_missing(words)
        os.unlink(os.path.join(self.home, PAIRING, "pairing.json"))
        self.assert_missing("this computer is not paired with Muse. Run: %s pair" % setup)
        words = "muse-client 0.5.0 is needed, installed: %s. Run: "
        words += 'cd "%s" && npm ci --ignore-scripts' % self.folder
        write('{"version": "0.6.0"}', self.client, "package.json")
        self.assert_missing(words % "0.6.0")
        write('{"version": "0.5.0"}', self.client, "package.json")  # Half of a package.
        self.assert_missing("ERR_MODULE_NOT_FOUND")
        self.assertNotIn("Cannot find", self.refused())  # Only our words, and those of muse-client.
        shutil.rmtree(os.path.join(self.folder, "node_modules"))
        self.assert_missing(words % "none")
        self.assertEqual(self.heard(), [])

    def test_the_check_when_all_is_there(self):
        self.scene(answer("Four.\nRESULT: 4"))
        code, said = self.check()
        self.assertEqual(code, 0, said)
        self.assertIn("Ready to use", said)
        self.assertEqual(self.heard(), [])
        sid = self.start(TARGET, text="2 + 2?")
        self.assertEqual(self.ends(sid)[1], "4")

    def test_the_leaked_roots_are_not_trusted(self):
        code = """
            import tls from 'node:tls'
            import { X509Certificate } from 'node:crypto'
            const nameOf = (pem) => new X509Certificate(pem).subject
            const roots = () => tls.getCACertificates().map(nameOf)
            const all = roots().length
            await (await import(process.argv[1])).library()
            console.log(JSON.stringify([all, roots()]))
        """
        module = "file://" + os.path.join(self.folder, "muse.mjs")
        done = subprocess.run(
            ["node", "--input-type=module", "-e", code, module], stdout=subprocess.PIPE
        )
        count, left = json.loads(done.stdout.decode("utf-8"))
        self.assertGreater(len(left), 50)
        self.assertLessEqual(count - len(left), 2)
        for name in ("emSign ECC Root CA - G3", "AAA Certificate Services"):
            self.assertFalse([row for row in left if name in row], name)

    def setup_mjs(self, *args, typed=None, ctrl_c_at=None):
        """(exit code, all that is on the screen). With `typed`, in a terminal."""
        command = ["node", os.path.join(self.folder, "setup.mjs")] + list(args)
        if typed is None:
            done = subprocess.run(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT
            )
            return done.returncode, done.stdout.decode("utf-8")
        ours, theirs = pty.openpty()
        self.addCleanup(os.close, ours)
        proc = subprocess.Popen(
            command, stdin=theirs, stdout=theirs, stderr=theirs, start_new_session=True
        )
        os.close(theirs)
        steps = {b"press Return: ": lambda: os.write(ours, typed)}
        if ctrl_c_at:  # As the terminal does it while nobody reads the keys.
            steps[ctrl_c_at] = lambda: proc.send_signal(signal.SIGINT)
        screen = self.act_on_the_screen(ours, steps)
        return proc.wait(20), screen

    @staticmethod
    def act_on_the_screen(terminal, steps):
        """All that is shown. Each step is done once, when its words are there."""
        screen, deadline = b"", time.monotonic() + 20
        while time.monotonic() < deadline:
            if not select.select([terminal], [], [], 0.1)[0]:
                continue
            try:
                piece = os.read(terminal, 4096)
            except OSError:  # The end on Linux; on macOS it is an empty piece.
                break
            if not piece:
                break
            screen += piece
            for words in [words for words in steps if words in screen]:
                steps.pop(words)()
        return screen.decode("utf-8")

    def test_the_token_is_asked_for_and_never_shown(self):
        self.scene()
        pairing = os.path.join(self.home, PAIRING)
        shutil.rmtree(pairing)
        code, said = self.setup_mjs("pair")
        self.assertEqual(code, 1)
        self.assertIn("run this in a terminal", said)
        token = "mgst_" + "notreal" * 6
        code, said = self.setup_mjs("pair", typed=token.encode() + b"\r")
        self.assertEqual(code, 0, said)
        self.assertIn("https://gadgets.muse.ai/settings/sdk-tokens", said)
        self.assertIn("MuseGadgetABCDEF", said)
        self.assertIn("Paired.", said)
        self.assertNotIn("notreal", said)
        self.assertEqual(read(pairing, "sdk_token"), token)
        self.assertNotIn("still in", said)
        code, said = self.setup_mjs("pair", typed=b"")
        self.assertEqual((code, "paired already" in said), (0, True), said)
        self.assertIn("other programs that use muse-client", said)
        self.assertNotIn("still in", said)

    def test_a_pairing_that_comes_to_nothing(self):
        self.scene()
        pairing = os.path.join(self.home, PAIRING)
        left = 'The token is still in "%s"' % pairing
        for typed, words, more in (
            (b"nonsense\r", "setup.mjs: Invalid SDK token format", {}),
            (b"\x03", "setup.mjs: stopped", {}),  # Ctrl-C
            (b"\x04", "setup.mjs: stopped", {}),  # Ctrl-D
            (b"mgst_goes-away\r", "Phone disconnected. Run node setup.mjs pair to retry.", {}),
            (b"mgst_full-disk\r", "setup.mjs: ENOSPC", {}),
            (b"mgst_no-phone\r", "setup.mjs: stopped", {"ctrl_c_at": b"Device: "}),
        ):
            shutil.rmtree(pairing, True)
            code, said = self.setup_mjs("pair", typed=typed, **more)
            self.assertEqual(code, 1, said)
            self.assertIn(words, said)
            self.assertNotIn(SECRET, said)
            # muse-client saves the token before it looks for the phone.
            has_token = os.path.exists(os.path.join(pairing, "sdk_token"))
            self.assertEqual((has_token, left in said), (typed[:4] == b"mgst",) * 2, said)
        self.assertIn(left, self.setup_mjs("check")[1])

    def test_check_and_unpair(self):
        self.scene()
        self.assertEqual(self.setup_mjs("check"), (0, "Connected to Muse. Nothing was sent.\n"))
        self.assertEqual(self.calls(), ["CONNECT", "CLOSE"])
        code, said = self.setup_mjs("unpair")
        gone = "The pairing on this computer is deleted, also for other programs that use "
        self.assertEqual((code, said.split(". ")[0]), (0, gone + "muse-client"))
        self.assertNotIn("still in", said)
        write(SECRET, self.home, PAIRING, "sdk_token")
        code, said = self.setup_mjs("unpair")
        self.assertEqual((code, said.split(". ")[0]), (0, "There was no pairing"))
        self.assertIn('The token is still in "%s"' % os.path.join(self.home, PAIRING), said)
        self.assertNotIn(SECRET, said)
        code, said = self.setup_mjs("check")
        self.assertEqual(code, 1)
        self.assertIn("setup.mjs: this computer is not paired with Muse", said)
        for args in ((), ("help",), ("pair", SECRET)):
            usage = 1, "setup.mjs: usage: node setup.mjs pair | check | unpair\n"
            self.assertEqual(self.setup_mjs(*args), usage)


if __name__ == "__main__":
    unittest.main()
