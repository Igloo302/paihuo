"""Every route has an MCP tool, and both ways in give the same answer."""

import json
import os
import re
import unittest

from tests.harness import ROOT, ServerCase
from tests.test_mcp import McpCalls

LISTS = ("targets", "sessions", "pending")  # They work without Island too.
ISLAND_ONLY = ("usage", "earlier", "find", "tasks", "inbox", "resume", "restart")
ARGS = "print(json.dumps({'args': args}))\n"
# A tool, the query of its route, and the same as arguments of the tool.
ASKS = (
    ("targets", "", {}),
    ("sessions", "", {}),
    ("pending", "", {}),
    ("health", "", {}),
    ("usage", "", {}),
    ("earlier", "", {}),
    ("earlier", "?limit=", {"limit": ""}),
    ("earlier", "?limit=7", {"limit": 7}),
    ("earlier", "?limit=+7+", {"limit": " 7 "}),
    ("earlier", "?limit=51", {"limit": 51}),
    ("earlier", "?limit=0", {"limit": 0}),
    ("earlier", "?limit=x", {"limit": "x"}),
    ("find", "?q=x", {"q": "x"}),
    ("find", "?q=+x%0Ay+&timeout=9", {"q": " x\ny ", "timeout": 9}),
    ("find", "?q=x&timeout=601", {"q": "x", "timeout": 601}),
    ("find", "?q=x&timeout=0", {"q": "x", "timeout": 0}),
    ("find", "?q=x&timeout=x", {"q": "x", "timeout": "x"}),
    ("find", "?timeout=x", {"timeout": "x"}),
    ("find", "?q=+", {"q": " "}),
    ("find", "?q=%00", {"q": "\0"}),
    ("tasks", "", {}),
    ("tasks", "?pending=1", {"pending": True}),
    ("tasks", "?pending=0", {"pending": False}),
    ("tasks", "?pending=yes", {"pending": "yes"}),
    ("inbox", "", {}),
    ("inbox", "?limit=0", {"limit": 0}),
    ("inbox", "?limit=+007+", {"limit": " 007 "}),
    ("inbox", "?limit=x", {"limit": "x"}),
)
SIDS = ({}, {"sid": " "}, {"sid": 5}, {"sid": "acp-zzzz"}, {"sid": " isl-000001 "})
MISSING = None
FAILING = ARGS + "sys.stderr.write('no')\nsys.exit(3)\n"
OUTPUTS = (
    ARGS + "sys.stderr.write('old data')\n",
    "print(json.dumps(args))\n",
    "print('not JSON')\n",
    "print(json.dumps({'args': args, 'more': 'x' * 9000}))\n",
    "print(json.dumps({'v': 1, 'targets': [{'id': 'claude'}], 'sessions': ["
    "{'sid': 'isl-1', 'activity': 'processing', 'attention': 'permission'},"
    "{'sid': 'isl-2', 'activity': 'done'}]}))\n",
)


def content(name, status, payload):
    """(isError, what the tool has to say) for this answer of its route."""
    code = 0 if name in LISTS else payload.get("exit_code")
    if status != 200 or code:
        return True, payload
    try:
        said = json.loads(payload["stdout"])
    except (KeyError, ValueError):
        said = None
    if not isinstance(said, dict):
        return False, payload
    notes = {k: v for k, v in payload.items() if k not in ("exit_code", "stdout")}
    if not notes["stderr"]:
        del notes["stderr"]
    return False, dict(said, **notes)


class RouteTest(McpCalls, ServerCase):
    def native(self, name, query, arguments):
        if name in ("archive", "open", "resume", "restart"):
            return self.call("POST", "/" + name, arguments)
        return self.call("GET", "/" + name + query)

    def test_every_route_has_a_tool(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            rows = re.findall(r"^\| (GET|POST) \| (.*?) \| ", fh.read(), re.M)
        routes = {}
        for method, paths in rows:
            for name in re.findall(r"`/([a-z]+)[?`]", paths):
                routes[name] = method
        self.assertEqual(routes.pop("mcp"), "POST")
        tools = {tool["name"]: tool for tool in self.mod.MCP_TOOLS}
        self.assertEqual(len(tools), len(self.mod.MCP_TOOLS))
        self.assertEqual(set(tools), set(routes))
        for name, method in routes.items():
            hints = tools[name]["annotations"]
            self.assertEqual(hints["readOnlyHint"], method == "GET", name)
            self.assertIs(tools[name]["inputSchema"]["additionalProperties"], False)

    def same(self, script, asks):
        """The answers of the tools and of their routes, with this fake Island."""
        self.mod.ISLAND_HEALTH = (float("-inf"), None)
        if script:
            self.fake_island(script)
        for name, query, arguments in asks:
            answer = content(name, *self.native(name, query, arguments))
            case = (script, name, arguments)
            self.assertEqual(self.tool_json(name, arguments), answer, case)

    def test_a_tool_says_what_its_route_says(self):
        self.wait(self.start("cli:fail"))
        posts = ("archive", "open", "resume", "restart")
        asks = ASKS + tuple((name, "", body) for name in posts for body in SIDS)
        for script in (MISSING, ARGS, FAILING):
            self.same(script, asks)

    def test_whatever_island_prints(self):
        asks = [(name, "", {}) for name in LISTS + ("usage", "health")]
        asks.append(("archive", "", {"sid": "isl-000001"}))
        for script in OUTPUTS:
            self.same(script, asks)

    def test_what_island_is_asked(self):
        asked = []

        def run_island(args, timeout=60, **_options):
            asked.append((args, timeout))
            return 0, "{}", "", False

        self.mod.run_island = run_island
        x = {"q": "x"}
        for name, arguments, args, timeout in (
            ("usage", None, ["usage"], 60),
            ("earlier", None, ["earlier", "--limit", "20"], 60),
            ("earlier", {"limit": None}, ["earlier", "--limit", "20"], 60),
            ("earlier", {"limit": 10**30}, ["earlier", "--limit", "50"], 60),
            ("find", {"q": "a b"}, ["find", "a b", "--timeout", "30"], 60),
            ("find", dict(x, timeout=90), ["find", "x", "--timeout", "90"], 95),
            ("find", dict(x, timeout=999), ["find", "x", "--timeout", "600"], 605),
            ("tasks", {"pending": None}, ["tasks"], 60),
            ("tasks", {"pending": True}, ["tasks", "--pending"], 60),
            ("inbox", None, ["inbox"], 60),
            ("inbox", {"limit": 5}, ["inbox", "--limit", "5"], 60),
            ("archive", {"sid": " isl-000001 "}, ["archive", "isl-000001"], 60),
            ("resume", {"sid": "isl-000001"}, ["resume", "isl-000001"], 60),
            ("restart", {"sid": "isl-000001"}, ["restart", "isl-000001"], 60),
        ):
            del asked[:]
            self.assertEqual(self.tool_json(name, arguments), (False, {}), name)
            self.assertEqual(asked, [(args, timeout)])

    def test_arguments_that_only_json_can_hold(self):
        self.fake_island("print('island was called')\n")
        for name, arguments, error in (
            ("earlier", {"limit": True}, "limit must be an integer"),
            ("earlier", {"limit": 1.5}, "limit must be an integer"),
            ("earlier", {"limit": -1}, "limit must be >= 1"),
            ("find", {"q": 5}, "q required"),
            ("find", {"q": ["x"]}, "q required"),
            ("find", {"q": "x", "timeout": False}, "timeout must be an integer"),
            ("find", {"q": "x", "timeout": [1]}, "timeout must be an integer"),
            ("inbox", {"limit": {}}, "limit must be an integer"),
            ("inbox", {"limit": -1}, "limit must be >= 0"),
        ):
            answer = self.tool_json(name, arguments)
            self.assertEqual(answer, (True, {"error": error}), (name, arguments))

    def test_without_island(self):
        for name in LISTS:
            self.assertEqual(self.tool_ok(name)["island"], "missing", name)
        self.assertEqual(self.tool_ok("health")["island"], "missing")
        for name in ISLAND_ONLY:
            failed, payload = self.tool_json(name, {"q": "x", "sid": "isl-000001"})
            self.assertEqual((failed, payload["exit_code"]), (True, 127), name)
            self.assertIn("No such file", payload["stderr"], name)
            self.assertIn(self.mod.ISLAND, payload["stderr"], name)
            [tool] = [tool for tool in self.mod.MCP_TOOLS if tool["name"] == name]
            self.assertIn("Vibe Island", tool["description"], name)

    def test_output_that_was_cut_off(self):
        """It is no JSON any more, so the description has to say what that means."""
        self.fake_island("print(json.dumps({'more': 'x' * 9000}))\n")
        tools = {tool["name"]: tool["description"] for tool in self.mod.MCP_TOOLS}
        for name in ("usage", "earlier", "find", "tasks", "inbox"):
            self.assertIs(self.tool_ok(name, {"q": "x"})["truncated"], True, name)
            self.assertIn("If truncated is true", tools[name], name)

    def test_an_island_that_does_not_answer(self):
        self.fake_island("")
        self.mod.run_island = lambda *_args, **_options: (124, "", "slow", True)
        for name in LISTS + ISLAND_ONLY + ("archive",):
            failed, payload = self.tool_json(name, {"q": "x", "sid": "isl-000001"})
            self.assertEqual((failed, payload["error"]), (True, "timeout"), name)

    def test_lists_of_sessions(self):
        rows = [
            {"sid": "isl-1", "activity": "processing", "attention": "permission"},
            {"sid": "isl-2", "activity": "done"},
        ]
        self.fake_island("print(json.dumps({'sessions': %r}))\n" % rows)
        sid = self.start("cli:echo")
        self.wait(sid)

        def listed(name):
            payload = self.tool_ok(name)
            self.assertNotIn("stdout", payload)
            return {row["sid"] for row in payload["sessions"]}

        self.assertEqual(listed("sessions"), {sid, "isl-1", "isl-2"})
        self.assertEqual(listed("pending"), {"isl-1"})
        self.fake_island("sys.exit('Vibe Island is not running')\n")
        self.assertEqual(listed("sessions"), {sid})
        payload = self.tool_ok("pending")
        self.assertEqual((payload["sessions"], payload["island"]), ([], "error"))
        self.assertEqual(payload["stderr"], "Vibe Island is not running\n")

    def test_archive_ends_a_session_and_hides_it(self):
        self.fake_island("print('island was called')\n")
        sid = self.start("acp:hang")
        for name in ("resume", "restart"):
            failed, payload = self.tool_json(name, {"sid": sid})
            error = "acp session cannot resume or restart"
            self.assertEqual((failed, payload), (True, {"error": error}))
        [row] = self.tool_ok("sessions")["sessions"]
        self.assertEqual((row["sid"], row["activity"]), (sid, "processing"))
        self.assertEqual(self.tool_ok("archive", {"sid": sid})["exit_code"], 0)
        self.assertEqual(self.tool_ok("sessions")["sessions"], [])
        self.assertEqual(self.tool_ok("wait", {"sid": sid})["activity"], "done")
        self.assertIn("markdown", self.tool_ok("show", {"sid": sid}))
        failed, payload = self.tool_json("send", {"sid": sid, "text": "more"})
        self.assertEqual((failed, payload["error"]), (True, "acp session expired"))


if __name__ == "__main__":
    unittest.main()
