"""Plugins: which ones paihuo loads, why not the others, and where it says so."""

import contextlib
import io
import json
import os
import subprocess
import sys
import unittest

from tests.harness import MISSING, PluginCase, free_port, http_json, write_state_dir

LONG = "x" * 65
BAD_FIELDS = (
    # field, bad values, what the reason has to say
    ("api", (MISSING, None, "1", 1.0, True, 0, 2, -1, [1]), "api"),
    ("name", (MISSING, None, "", 5, "Echo", "1echo", "e_cho", "e" * 33, "é"), "name"),
    ("version", (MISSING, None, "", "  ", 1, "1\n2", "v" * 41), "version"),
    ("about", (5, ["x"], {}), "about"),
    ("cmd", (MISSING, None, "", " ", 5, ["python3"], "a\0b", "~a\0b/c"), "cmd"),
    ("args", ("x", 5, [5], [None], {"a": "b"}, ["a\0b"]), "args"),
    ("targets", (MISSING, None, [], "plain", {"plain": 1}, [5], [""]), "targets"),
    ("targets", (["a b"], ["a/b"], ["a:b"], [".a"], ["a\n"], [LONG]), "targets"),
    ("targets", (["plain", "plain"],), "targets"),
    ("accepts", ("model", [5], ["run"], ["model", "text"], {"model": True}), "accepts"),
    # The default of a test accepts nothing, so nothing can be accepted later.
    ("accepts_on_send", ("model", [5], ["folder"], ["model"], {"model": 1}), "accepts_on_send"),
    ("models", ("big", ["big"], [{}], [{"id": 5}], [{"id": ""}], {"id": "big"}), "models must"),
    ("models", ([{"id": "big", "label": 5}], [{"id": "a\nb"}]), "models must"),
    ("efforts", ("high", ["high"], [{"label": "High"}]), "efforts must"),
    ("multi_turn", (1, 0, "false", []), "multi_turn"),
    ("concurrent", (0, -1, 1.0, True, "1", [1]), "concurrent"),
    ("env", ("A", [5], [""], ["A B"], ["A=1"], ["1A"], {"A": "1"}), "env"),
    ("files", (1, 0, "true", "", [], {}), "files must be true or false"),
    (
        "tier",
        ("beta", "", 1, True, [], {}, ["experimental"], "Experimental"),
        "tier must be standard or experimental",
    ),
)
RESERVED = ("acp", "cli", "a2a", "island", "paihuo")


class ManifestTest(PluginCase):
    def reason(self, name="echo"):
        """Why the plugin is not used: /targets and /start have to agree."""
        reason = self.states()[name]
        self.assertNotEqual(reason, "ok")
        self.assertNotIn("\n", reason)
        self.assertFalse([one for one in self.ids() if one.startswith(name + ":")])
        status, payload = self.try_start(name + ":plain")
        self.assertEqual(status, 400, payload)
        wanted = {"error": "plugin cannot be used", "stderr": reason}
        self.assertEqual(payload, wanted)
        return reason

    def test_a_good_manifest_with_every_field(self):
        self.add(
            about="Sends back what it is told",
            accepts=["folder", "model", "effort"],
            accepts_on_send=["model"],
            models=[{"id": "big", "label": "The big one", "extra": 1}, {"id": "small", "label": None}],
            efforts=[{"id": "high"}],
            multi_turn=True,
            concurrent=2,
            env=["ECHO_TOKEN", "_x1"],
            files=True,
            tier="experimental",
        )
        self.assertEqual(self.states(), {"echo": "ok"})
        rows = {row["id"]: row for row in self.rows("/targets")[1]["targets"]}
        self.assertEqual(rows["echo:plain"]["models"][0], {"id": "big", "label": "The big one"})
        self.assertEqual(rows["echo:plain"]["models"][1], {"id": "small"})
        self.assertEqual(rows["echo:loud"]["efforts"], [{"id": "high"}])
        self.assertNotIn("models", rows["acp:mock"])
        self.add(models=None, efforts=[])
        [row] = [row for row in self.rows("/targets")[1]["targets"] if row["id"] == "echo:plain"]
        self.assertFalse({"models", "efforts"} & set(row))
        self.add(accepts=5, accepts_on_send=["model"])  # Both are wrong, and both are said.
        self.assertRegex(self.states()["echo"], "accepts must.*; accepts_on_send must")

    def test_every_bad_field_is_named(self):
        self.enable("echo")
        for field, values, word in BAD_FIELDS:
            for value in values:
                with self.subTest(field=field, value=repr(value)[:50]):
                    self.install(folder="echo", **{field: value})
                    self.assertIn(word, self.reason())

    def test_optional_fields_may_be_left_out(self):
        optional = ("about", "args", "accepts", "accepts_on_send", "models", "efforts", "multi_turn", "concurrent", "env", "files", "tier")
        for value in (MISSING, None):
            self.add(**dict.fromkeys(optional, value))
            self.assertEqual(self.states(), {"echo": "ok"})
            [plugin] = self.mod.load_plugins()
            self.assertEqual((plugin["args"], plugin["env"]), ([], []))
            self.assertIs(plugin["multi_turn"], True)
            self.assertIs(plugin["files"], False)
            self.assertEqual(plugin["tier"], "standard")

    def test_another_api_is_refused_with_both_numbers(self):
        self.add(api=2)
        self.assertRegex(self.reason(), r"\bapi\b.*\b2\b.*\b1\b")

    def test_the_names_of_other_kinds_are_reserved(self):
        for name in RESERVED:
            self.add(name)
            self.assertIn("reserved", self.states()[name], name)
            self.assertNotIn(name + ":plain", self.ids())

    def test_the_names_of_targets_that_have_moved_are_free(self):
        for name in ("grokbot", "doubao"):
            self.add(name)
            self.assertEqual(self.states(), {name: "ok"})
            self.assertIn(name + ":plain", self.ids())

    def test_a_plugin_cannot_take_the_place_of_another_kind(self):
        self.add("acp", targets=["ok"])
        sid = self.start("acp:ok")
        self.wait(sid)
        self.assertEqual(self.result(sid)["result"], "ok 1")
        self.assertEqual(self.messages(), [])

    def test_the_name_has_to_be_that_of_the_folder(self):
        self.install("other", folder="echo")
        self.enable("echo")
        reason = self.reason()
        self.assertIn('"other"', reason)
        self.assertIn("echo", reason)

    def test_all_problems_are_given_at_once(self):
        self.add(api=7, cmd="", targets=[], env=[5])
        reason = self.reason()
        for word in ("api", "cmd", "targets", "env"):
            self.assertIn(word, reason)

    def test_unknown_fields_do_not_stop_a_plugin(self):
        self.add(homepage="https://example.com/", icon={"a": [1]})
        self.assertEqual(self.states(), {"echo": "ok"})

    def test_a_folder_that_is_not_there(self):
        self.enable("echo")
        self.assertIn("plugins/echo", self.reason())

    def test_a_folder_without_a_manifest(self):
        os.makedirs(os.path.join(self.dir, "plugins", "echo"))
        self.enable("echo")
        self.assertIn("plugin.json", self.reason())

    def test_a_manifest_that_cannot_be_read(self):
        self.enable("echo")
        for text in ("", "{", "[]", '"echo"', "null", "[" * 200000, '{"api": NaN}'):
            self.write_manifest("echo", text)
            self.reason()
        path = os.path.join(self.write_manifest("echo", ""), "plugin.json")
        with open(path, "wb") as fh:
            fh.write(b'{"name": "\xff"}')
        self.assertIn("plugin.json", self.reason())
        os.unlink(path)
        os.mkdir(path)
        self.assertIn("plugin.json", self.reason())

    def test_a_manifest_that_could_block_paihuo(self):
        """/health reads it too, and needs no key."""
        self.enable("echo")
        folder = self.write_manifest("echo", '{"api": %s}' % ("1" * 5000))
        self.assertIn("a number is too long", self.reason())
        path = os.path.join(folder, "plugin.json")
        os.unlink(path)
        os.mkfifo(path)
        self.assertIn("plugin.json is not a file", self.reason())
        self.assertEqual(self.call("GET", "/health")[1]["targets"]["plugins"], 0)

    def test_paths_belong_to_the_folder_of_the_plugin(self):
        home = os.path.expanduser("~")
        args = ["run.py", "./a", "b/c", "~/d", "/e", "-u", "word", "@x/y"]
        path = self.add(cmd="./run.sh", args=args)
        [plugin] = self.mod.load_plugins()
        self.assertEqual(plugin["cmd"], os.path.join(path, "run.sh"))
        wanted = [os.path.join(path, name) for name in ("run.py", "a", "b/c")]
        wanted += [os.path.join(home, "d"), "/e", "-u", "word", "@x/y"]
        self.assertEqual(plugin["args"], wanted)
        self.install(cmd="python3")
        self.assertEqual(self.mod.load_plugins()[0]["cmd"], "python3")


class EnabledTest(PluginCase):
    ISLAND = (
        "if args[0] == 'start' and '--list' not in args:\n"
        "    print(json.dumps({'sid': 'isl-' + args[1]}))\n"
        "else:\n"
        "    print(json.dumps({'v': 1, 'targets': [], 'sessions': []}))\n"
    )

    def goes_to_island(self, target):
        status, payload = self.try_start(target)
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["sid"], "isl-" + target)

    def test_nothing_runs_because_it_lies_in_the_folder(self):
        self.fake_island(self.ISLAND)
        self.install()
        for text in (None, "[]", "{", "{}", "", '["echo"]', '[{"permission": "work"}]'):
            if text is not None:
                self.write_enabled(text)
            self.assertIsNone(self.states(), text)
            self.assertNotIn("echo:plain", self.ids(), text)
            self.goes_to_island("echo:plain")
        self.assertEqual(self.messages(), [])

    def told(self):
        """What stderr says about plugins.json when it is read twice."""
        with contextlib.redirect_stderr(io.StringIO()) as said:
            self.mod.load_plugins()
            self.mod.load_plugins()
        return said.getvalue()

    def test_a_mistake_in_the_list_is_told_on_stderr(self):
        self.install()
        entry = '{"name": "echo", "permission": "work"}'
        for text, words in (
            ("[%s,]" % entry, "plugins.json is not valid JSON: .* line 1 column"),
            (entry, "plugins.json has to hold a list"),
            ('["echo", %s]' % entry, 'every entry in plugins.json needs a "name"'),
            ('[{"permission": "work"}]', 'every entry in plugins.json needs a "name"'),
        ):
            self.write_enabled(text)
            self.assertRegex(self.told(), "^" + words + ".*\n$")
            self.write_enabled("[%s]" % entry)
            self.assertEqual(self.told(), "")

    def test_changes_need_no_restart(self):
        self.fake_island(self.ISLAND)
        self.goes_to_island("echo:plain")
        self.add()
        self.wait(self.start("echo:plain"))
        self.install(targets=["soft"], version="0.2.0")
        self.assertIn("echo:soft", self.ids())
        self.assertNotIn("echo:plain", self.ids())
        sid = self.start("echo:soft")
        entry = self.mod.load_registry()["sessions"][sid]
        self.assertEqual(entry["plugin"], "echo 0.2.0")
        self.enable("echo", permission="readonly")
        self.assertEqual(self.mod.load_plugins()[0]["permission"], "readonly")
        self.enable()
        self.assertIsNone(self.states())
        self.goes_to_island("echo:soft")

    def test_only_a_name_with_a_target_is_a_plugin(self):
        self.fake_island(self.ISLAND)
        self.add()
        for target in ("echo", "Echo:plain", "ech:plain", "echo2:plain"):
            self.goes_to_island(target)

    def test_a_target_that_the_plugin_does_not_have(self):
        self.add()
        for target in ("echo:", "echo:other", "echo:Plain", "echo:plain:x"):
            answer = 400, {"error": "unknown echo target"}
            self.assertEqual(self.try_start(target), answer, target)
        self.assertEqual(self.messages(), [])

    def test_the_permission_is_the_decision_of_the_user(self):
        self.install(permission="work")
        for value in (MISSING, None, "", "all", True):
            self.enable("echo", permission=value)
            self.assertIn("permission", self.states()["echo"], value)
            self.assertEqual(self.try_start("echo:plain")[0], 400)

    def test_the_time_limit(self):
        self.install()
        for value, limit in ((MISSING, 600), (None, 600), (1, 1), (86400, 86400)):
            self.enable("echo", timeout=value)
            self.assertEqual(self.mod.load_plugins()[0]["timeout"], limit)
        for value in (0, -1, 86401, 1.5, "60", True, [60]):
            self.enable("echo", timeout=value)
            self.assertIn("timeout", self.states()["echo"], value)

    def test_a_name_never_leads_out_of_the_folder(self):
        for name in ("../echo", "/echo", "echo/..", "..", "Echo", "e" * 33):
            self.install("echo", folder="echo")
            self.enable(name)
            self.assertIn("name", self.states()[name], name)
            self.assertNotIn("echo:plain", self.ids())

    def test_a_plugin_that_is_listed_twice_is_not_used(self):
        """Which of two permissions counts would be a guess."""
        self.install()
        rows = [{"name": "echo", "permission": p} for p in ("readonly", "work")]
        self.write_enabled(json.dumps(rows))
        self.assertIn("twice", self.states()["echo"])
        self.assertEqual(self.try_start("echo:plain")[0], 400)

    def test_one_bad_entry_does_not_stop_the_others(self):
        self.install()
        rows = [5, None, {}, {"name": 5}, {"name": " "}, {"name": "gone"}]
        rows += [{"name": "echo", "permission": "work", "note": "mine"}]
        self.write_enabled(json.dumps(rows))
        states = self.states()
        self.assertEqual(sorted(states), ["echo", "gone"])
        self.assertEqual(states["echo"], "ok")
        self.wait(self.start("echo:plain"))


class ListingTest(PluginCase):
    def setUp(self):
        super().setUp()
        self.install()
        self.enable("echo", "bad")

    def test_the_rows_look_like_those_of_other_kinds(self):
        payload, data = self.rows("/targets")
        self.assertEqual(payload["plugins"]["echo"], "ok")
        self.assertIn("plugins/bad", payload["plugins"]["bad"])
        rows = [
            {
                "id": "echo:" + name,
                "label": name,
                "agent": "echo",
                "agentKey": "echo",
                "folder": None,
                "tier": "standard",
            }
            for name in ("plain", "loud")
        ]
        self.assertEqual(data["targets"][-2:], rows)

    def test_the_mcp_tool_says_the_same(self):
        call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}

        def use(name, **arguments):
            body = dict(call, params={"name": name, "arguments": arguments})
            result = self.call("POST", "/mcp", body)[1]["result"]
            return result["isError"], json.loads(result["content"][0]["text"])

        failed, said = use("targets")
        self.assertFalse(failed)
        self.assertEqual(said["plugins"], self.states())
        self.assertEqual([row["id"] for row in said["targets"]], self.ids())
        failed, said = use("start", target="echo:plain", text="hi")
        self.assertFalse(failed, said)
        failed, done = use("wait", sid=said["sid"], timeout=20)
        self.assertEqual(done["activity"], "waiting_for_input")
        failed, said = use("start", target="bad:plain", text="hi")
        self.assertTrue(failed)
        self.assertEqual(said["error"], "plugin cannot be used")

    def test_an_island_that_does_not_answer_hides_the_list(self):
        self.fake_island("")
        self.mod.run_island = lambda *args, **options: (124, "", "late", True)
        status, payload = self.call("GET", "/targets")
        self.assertEqual(status, 504)
        self.assertNotIn("plugins", payload)

    def health(self):
        status, payload = http_json(self.port, "GET", "/health")
        self.assertEqual(status, 200, payload)
        return payload["targets"]["plugins"]

    def test_health_counts_targets_and_starts_nothing(self):
        self.assertEqual(self.health(), 2)
        self.install("more", targets=["one"])
        self.enable("echo", "bad", "more")
        self.assertEqual(self.health(), 3)
        self.assertEqual(self.messages(), [])

    def test_health_creates_nothing_and_never_fails(self):
        os.unlink(os.path.join(self.dir, "plugins.json"))
        before = sorted(os.listdir(self.dir))
        self.assertEqual(self.health(), 0)
        self.assertEqual(sorted(os.listdir(self.dir)), before)
        for text in ("", "{", '{"a": 1}', "[" * 200000, '[{"name": "~a\\u0000b"}]'):
            self.write_enabled(text)
            self.assertEqual(self.health(), 0, text[:40])
        self.enable("echo")
        for text in ("", "{", "[" * 200000, '{"api": 1, "cmd": "~a\\u0000b/c"}'):
            self.write_manifest("echo", text)
            self.assertEqual(self.health(), 0, text[:40])
        self.mod.PLUGINS_PATH = os.path.join(self.dir, "gone", "plugins.json")
        self.assertEqual(self.health(), 0)

    def test_a2a_does_not_offer_plugins(self):
        card = "/a2a/echo:plain/.well-known/agent-card.json"
        self.assertEqual(http_json(self.port, "GET", card)[0], 404)


class FileTest(PluginCase):
    def test_the_list_is_created_empty_like_the_others(self):
        path = os.path.join(self.dir, "plugins.json")
        self.assertFalse(os.path.exists(path))
        self.rows("/targets")
        with open(path) as fh:
            self.assertEqual(fh.read(), "[]\n")
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertIsNone(self.states())

    def boot(self, name, enabled=None):
        """Start the real program in a new folder; returns (folder, its stderr)."""
        folder = os.path.join(self.dir, name)
        os.mkdir(folder)
        write_state_dir(folder)
        if enabled is not None:
            with open(os.path.join(folder, "plugins.json"), "w") as fh:
                fh.write(enabled)
        port = free_port()
        env = dict(os.environ, HOME=folder, PAIHUO_PORT=str(port))
        proc = subprocess.Popen(
            [sys.executable, os.path.join(folder, "paihuo.py")],
            env=env,
            stderr=subprocess.PIPE,
        )
        said = []
        try:
            while not said or (said[-1] and b"listening" not in said[-1]):
                said.append(proc.stderr.readline())
        finally:
            proc.terminate()
            proc.communicate(timeout=30)
        return folder, said

    def test_the_first_start_creates_the_list(self):
        folder, said = self.boot("first")
        self.assertEqual(len(said), 1)
        self.assertIn(b"listening", said[0])
        with open(os.path.join(folder, "plugins.json")) as fh:
            self.assertEqual(json.load(fh), [])

    def test_a_start_tells_what_is_wrong_with_the_list(self):
        _folder, said = self.boot("second", "{")
        self.assertEqual(len(said), 2, said)
        self.assertIn(b"plugins.json is not valid JSON", said[0])
        self.assertIn(b"listening", said[1])


if __name__ == "__main__":
    unittest.main()
