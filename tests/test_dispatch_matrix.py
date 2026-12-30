"""Every way in, times every kind of target: who can give a task to whom, and what comes back.

The tests of single pairs are made from WAYS and KINDS, so a new kind of target is one line there.
stub_worker.py plays all agents. One server and one other machine serve all tests, and the names of
the targets are the same on both, so an agent there can do what one here can.

    PAIHUO_TEST_SERVER="node ts/src/main.ts" python3 -m unittest tests.test_dispatch_matrix

tries another server. It has no other machine, because the TypeScript version knows none yet.
"""

import json
import os
import sys
import unittest
import uuid
from collections import namedtuple
from unittest import mock
from urllib.parse import quote

from tests import outside
from tests.harness import ROOT, A2aCase, ServerCase
from tests.stub_worker import LIMIT, Paihuo
from tests.test_nodes import Machine, until

STUB_WORKER = os.path.join(ROOT, "tests", "stub_worker.py")
ALONE = "that server has no other machine and takes no A2A" if outside.command() else ""

# `agent`: what the target is where it runs, and `away`: that is on the other machine. `places`: how
# many of them, together with those of the other kinds, fill all places. "acp" and "plugin" share
# theirs, and so do "a2a" and "node" on the other machine. That one is full before the places here
# for a2a: targets are, so their own limit is not reached.
Kind = namedtuple("Kind", "name target agent away places")
KINDS = (
    Kind("cli", "cli:worker", "cli", False, 4),
    Kind("acp", "acp:worker", "acp", False, 2),
    Kind("plugin", "stub:worker", "plugin", False, 2),
    Kind("a2a", "a2a:worker", "cli", True, 2),
    Kind("node", "other/cli:worker", "cli", True, 2),
)


def signature(kind, giver=None):
    """How stub_worker.py signs as a target of this kind, for a giver that may be away itself."""
    away = kind.away != bool(giver and giver.away)
    return "%s %s" % (kind.agent, "there" if away else "here")


class Refused(Exception):
    """Nothing was started, for this reason."""


class Entry(A2aCase):
    """The server on this machine. It is no test, only what ServerCase has for one."""

    setUp = ServerCase.setUp  # That of A2aCase changes the module, which another server does not have.


class Routes(object):
    """/start, /wait and /show, or the tools of the same names."""

    def __init__(self, by):
        self.by = by

    def takes(self, _target):
        return True

    def start(self, case, target, order):
        refused, said = case.here.ask(self.by, "start", target=target, text=json.dumps(order))
        if refused:
            raise Refused(said["error"])
        return said["sid"]

    def finish(self, case, _target, sid):
        return case.here.finish(self.by, sid)


class Messages(object):
    """A2A: a message, and then its task."""

    def takes(self, target):
        return target.startswith(("acp:", "cli:"))

    def start(self, case, target, order):
        message = case.server.message(json.dumps(order))
        params = {"message": message, "configuration": {"returnImmediately": True}}
        said = case.server.rpc(target, "SendMessage", params)
        if "error" in said:
            raise Refused(said["error"]["message"])
        return said["result"]["task"]["id"]

    def finish(self, case, target, task_id):
        server = case.server
        task = server.finished(target, task_id, LIMIT)
        own = task["metadata"]["paihuo"]
        activity, result = case.here.finish("http", own["sid"])  # The other ways say the same of it.
        case.assertEqual(own["result"], result)
        # Another client of A2A knows nothing of `metadata`, only these.
        if activity == "failed":
            case.assertEqual((server.state(task), server.reason(task).splitlines()[0]), ("FAILED", result))
        else:
            last = server.text(task).splitlines()[-1]
            case.assertEqual((server.state(task), last), ("COMPLETED", "RESULT: " + result))
        return activity, result


WAYS = {"http": Routes("http"), "mcp": Routes("mcp"), "a2a": Messages()}


def write(folder, name, data):
    path = os.path.join(folder, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


def configure(folder, other):
    """The targets of one machine. `other` is the door of the other one, if there is one."""
    agent = {"name": "worker", "cmd": sys.executable, "permission": "work"}
    agent["args"] = [STUB_WORKER, os.path.join(folder, "door.json")]
    write(folder, "acp-targets.json", [agent])
    write(folder, "cli-targets.json", [dict(agent, args=agent["args"] + ["{prompt}"], extract="last-line")])
    write(folder, "plugins/stub/plugin.json", dict(agent, api=1, name="stub", version="1", targets=["worker"]))
    write(folder, "plugins.json", [{"name": "stub", "permission": "work"}])
    if other:
        url = "http://127.0.0.1:%d" % other["port"]
        peer = {"name": "other", "url": url, "token_file": other["key_file"]}
        write(folder, "nodes.json", [peer])
        write(folder, "a2a-targets.json", [dict(peer, name="worker", url=url + "/a2a/cli:worker/")])


def door_of(machine, port, folder):
    return {"machine": machine, "port": port, "key_file": os.path.join(folder, "api-key.txt")}


def open_door(folder, door):
    """Tells the agents of a machine where their paihuo is."""
    write(folder, "door.json", door)


class MatrixTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.kinds = [kind for kind in KINDS if not (ALONE and kind.away)]
        cls.server = Entry()
        cls.addClassCleanup(cls.end_server)
        cls.server.setUp()
        folder, machine, there = cls.server.dir, None, None
        if not ALONE:
            cls.server.mod.REMOTE_POLL_SEC = cls.server.mod.REMOTE_POLL_MAX_SEC = 0.05
            machine = Machine("other")
            cls.addClassCleanup(machine.close)
            there = door_of("there", machine.port, machine.dir)
        configure(folder, there)  # Before the question for the port: that starts another server.
        here = door_of("here", cls.server.port, folder)
        open_door(folder, here)
        cls.here = Paihuo(here["port"], cls.server.mod.API_KEY)
        cls.machines = [cls.here]
        if machine:
            configure(machine.dir, here)
            open_door(machine.dir, there)
            machine.start()
            cls.machines.append(Paihuo(machine.port, machine.key))
            cls.check_hop()

    @classmethod
    def check_hop(cls):
        """The machines have each other as nodes. If one passed on what comes from the other, every list
        of sessions would go round between them, and no test would ever end."""
        said = cls.here.ask("http", "start", target="other/other/cli:worker", text=json.dumps({"say": "back"}))[1]
        if said.get("error") != "no second hop":
            raise AssertionError("a node passes a request on to another node: %s" % said)

    @classmethod
    def end_server(cls):
        if not cls.server.doCleanups():
            raise AssertionError("the server did not end well")

    def tearDown(self):
        """No session goes on, and none keeps a place that the next test needs."""
        for machine in self.machines:
            for row in self.own_sessions(machine):
                refused, said = machine.ask("http", "archive", sid=row["sid"])
                self.assertFalse(refused, said)
        if not ALONE:  # No test takes all places of this kind, so none would miss one.
            self.assertEqual(self.server.mod.REMOTE_LIVE, {})

    def own_sessions(self, machine):
        rows = json.loads(machine.ask("http", "sessions")[1]["stdout"])["sessions"]
        return [row for row in rows if "/" not in row["sid"]]

    def go(self, way, target, order):
        """(activity, conclusion) of one task, from its start to its end."""
        return WAYS[way].finish(self, target, WAYS[way].start(self, target, order))

    def file(self):
        """The name of a file that is not there yet."""
        return os.path.join(self.server.dir, uuid.uuid4().hex)

    def batch(self, by, orders, **fields):
        """The rows of several tasks at once, one for each kind of target."""
        tasks = [{"id": kind.name, "target": kind.target, "text": json.dumps(orders[kind.name])} for kind in self.kinds]
        tasks = [dict(task, **fields) for task in tasks]
        refused, said = self.here.ask(by, "start", tasks=tasks, max_concurrent=16, wait=True, timeout=LIMIT)
        self.assertEqual((refused, said.get("timed_out")), (False, False), said)
        return said["sessions"]

    # One pair of a way in and a kind of target, or of two agents. make_tests() names them.

    def check_way(self, way, kind):
        if ALONE and (kind.away or way == "a2a"):
            self.skipTest(ALONE)
        if not WAYS[way].takes(kind.target):
            # A2A offers only the agents that are here themselves (SPEC.md, section 1).
            path = "/a2a/%s/" % quote(kind.target, safe=":")
            self.assertEqual(self.here.request("POST", path, {})[0], 404)
            return
        activity, result = self.go(way, kind.target, {"say": "yes"})
        self.assertEqual(result, "yes from " + signature(kind))
        self.assertIn(activity, ("waiting_for_input", "done"))
        activity, result = self.go(way, kind.target, {"fail": "out of paper"})
        self.assertEqual(activity, "failed")
        self.assertRegex(result, r"^FAIL .*out of paper")

    def check_pair(self, giver, taker, by):
        """One agent gives a task to another, and paihuo is all that they have in common."""
        if ALONE and (giver.away or taker.away):
            self.skipTest(ALONE)
        order = {"give": {"say": "done"}, "to": taker.target, "by": by}
        expected = "done from %s by way of %s" % (signature(taker, giver), signature(giver))
        self.assertEqual(self.go("http", giver.target, order)[1], expected)

    # All of them together.

    def fill(self):
        """Tasks in all places, over all ways: what opens the gate for them, and what is to come of them."""
        gate, running, started = self.file(), [], []
        for kind in self.kinds:
            for _ in range(kind.places):
                ways = [way for way in WAYS if WAYS[way].takes(kind.target) and not (ALONE and way == "a2a")]
                way, begun, word = ways[len(running) % len(ways)], self.file(), uuid.uuid4().hex
                task = WAYS[way].start(self, kind.target, {"say": word, "begun": begun, "after": gate})
                running.append((way, kind.target, task, "%s from %s" % (word, signature(kind))))
                started.append(begun)
        until(lambda: all(map(os.path.exists, started)))

        def end():
            with open(gate, "w"):
                pass
            for way, target, task, expected in running:
                activity, result = WAYS[way].finish(self, target, task)
                self.assertEqual(result, expected, (way, target, activity))

        return end

    def test_many_at_once_do_not_mix_up_their_answers(self):
        end = self.fill()
        for kind in self.kinds:
            with self.subTest(one_too_many=kind.name):
                try:  # The place that an a2a: target lacks is on the other machine, so it has a session here.
                    said = self.go("http", kind.target, {"say": "too much"})[1]
                except Refused as exc:
                    said = str(exc)
                self.assertRegex(said, "(cli|acp) concurrency limit")
        end()

    def test_trouble_with_one_harms_no_other(self):
        gate, neighbours = self.file(), []
        for kind, way in zip(self.kinds, ("http", "mcp") * len(self.kinds)):
            begun = self.file()
            task = WAYS[way].start(self, kind.target, {"say": kind.name, "begun": begun, "after": gate})
            neighbours.append((way, kind, task, begun))
        until(lambda: all(os.path.exists(begun) for _way, _kind, _task, begun in neighbours))

        for row in self.batch("http", {kind.name: {"hang": True} for kind in self.kinds}, timeout=1):
            with self.subTest(late=row["id"]):
                self.assertEqual((row["status"], row["result"]), ("timed_out", "FAIL task timeout after 1s"))
        for row in self.batch("mcp", {kind.name: {"fail": kind.name + " is ill"} for kind in self.kinds}):
            with self.subTest(failed=row["id"]):
                self.assertEqual(row["status"], "failed")
                self.assertRegex(row["result"], r"^FAIL .*%s is ill" % row["id"])
        for kind in self.kinds:
            with self.subTest(stopped=kind.name):
                begun = self.file()
                sid = WAYS["mcp"].start(self, kind.target, {"hang": True, "begun": begun})
                until(lambda: os.path.exists(begun))
                self.assertFalse(self.here.ask("http", "stop", sid=sid)[0])
                self.assertEqual(self.here.finish("http", sid), ("done", "FAIL stopped"))

        with open(gate, "w"):
            pass
        for way, kind, task, _begun in neighbours:
            with self.subTest(neighbour=kind.name):
                expected = "%s from %s" % (kind.name, signature(kind))
                self.assertEqual(WAYS[way].finish(self, kind.target, task)[1], expected)

    # Tasks that come back to where they are from. paihuo does not see that they belong together.

    def ring(self, by, *targets):
        """Each agent gives the task to the next, and waits. How many there were, and why no more."""
        number, reason = self.go("http", targets[0], {"ring": targets, "by": by})[1].split(" of them, then: ")
        return int(number), reason

    def test_a_loop_ends_when_no_place_is_left_and_leaves_none_taken(self):
        mod = self.server.mod
        # The second one finds only as many places as the first has given back.
        for by in ("http", "mcp"):
            self.assertEqual(self.ring(by, "cli:worker"), (mod.CLI_MAX_CONCURRENT, "cli concurrency limit"))
        both = mod.CLI_MAX_CONCURRENT + mod.ACP_MAX_CONCURRENT
        self.assertEqual(self.ring("mcp", "acp:worker", "cli:worker"), (both, "acp concurrency limit"))
        # These agents would take another turn, so they keep their places until they have been idle for long.
        with mock.patch.object(mod, "ACP_IDLE_TTL_SEC", 0):
            mod.reap_acp_idle()
        self.fill()()

    @unittest.skipIf(ALONE, ALONE)
    def test_a_loop_over_two_machines_ends_too(self):
        """Each request goes one machine far, and each agent makes a new one."""
        most = 2 * self.server.mod.CLI_MAX_CONCURRENT
        for by in ("mcp", "http"):
            self.assertEqual(self.ring(by, "other/cli:worker"), (most, "cli concurrency limit"))

    @unittest.skipIf(ALONE, ALONE)
    def test_a_node_passes_no_request_on_to_another_node(self):
        """From here to there and back again: refused there, and nothing runs."""
        target = "other/other/cli:worker"
        text = json.dumps({"say": "back"})
        for by in ("http", "mcp"):
            refused, said = self.here.ask(by, "start", target=target, text=text)
            self.assertEqual((refused, said), (True, {"error": "no second hop", "node": "other"}), by)
        for machine in self.machines:
            self.assertEqual(self.own_sessions(machine), [])
        tasks = [{"target": name, "text": text} for name in (target, "other/cli:worker", "cli:worker")]
        said = self.here.ask("http", "start", tasks=tasks, wait=True, timeout=LIMIT)[1]
        rows = [(row["status"], row["result"]) for row in said["sessions"]]
        expected = [("failed", "FAIL no second hop"), ("ok", "back from cli there"), ("ok", "back from cli here")]
        self.assertEqual(rows, expected)

    @unittest.skipIf(ALONE, ALONE)
    def test_an_a2a_target_of_a_node_is_a_way_around_that(self):
        """There paihuo is a client of A2A like any other, and does not say that the task is from a node."""
        ways = [(way, WAYS[way].start(self, "other/a2a:worker", {"say": way})) for way in ("http", "mcp")]
        for way, sid in ways:
            self.assertEqual(WAYS[way].finish(self, "other/a2a:worker", sid)[1], way + " from cli here")

    # What paihuo cannot do yet. For every way in, once it can.

    @unittest.skip("no target can wait for an approval yet (#81)")
    def test_an_agent_that_waits_for_an_approval(self):
        """The activity waiting_approval arrives over every way in, and the turn goes on after it."""

    @unittest.skip("paihuo hands on no artifacts yet (#82)")
    def test_the_artifacts_of_an_agent(self):
        """What one agent has made gets to the one that gave it the task."""


def make_tests():
    for way in WAYS:
        for kind in KINDS:
            name = "test_%s_to_%s" % (way, kind.name)
            setattr(MatrixTest, name, lambda self, way=way, kind=kind: self.check_way(way, kind))
    for row, giver in enumerate(KINDS):
        for column, taker in enumerate(KINDS):
            by = ("http", "mcp")[(row + column) % 2]
            name = "test_%s_gives_to_%s" % (giver.name, taker.name)
            setattr(MatrixTest, name, lambda self, pair=(giver, taker, by): self.check_pair(*pair))


make_tests()


if __name__ == "__main__":
    unittest.main()
