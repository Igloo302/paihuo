"""The example configs are copied as they are, so every entry has to load."""

import json
import os
import re
import shutil
import subprocess
import unittest
from unittest import mock

from tests.harness import ROOT, ServerCase


class ExampleConfigTest(ServerCase):
    def names(self, example, path, load):
        source = os.path.join(ROOT, example)
        shutil.copy(source, path)
        with open(source, encoding="utf-8") as fh:
            wanted = [item["name"] for item in json.load(fh)]
        self.assertEqual([item["name"] for item in load()], wanted)
        return wanted

    def test_every_acp_example_is_usable(self):
        self.names(
            "acp-targets.example.json",
            self.mod.ACP_TARGETS_PATH,
            self.mod.load_acp_targets,
        )

    def test_every_a2a_example_is_usable(self):
        self.names(
            "a2a-targets.example.json",
            self.mod.A2A_TARGETS_PATH,
            self.mod.load_a2a_targets,
        )

    def test_every_node_example_is_usable(self):
        self.names("nodes.example.json", self.mod.NODES_PATH, self.mod.load_nodes)

    def test_every_cli_example_is_usable_and_documented(self):
        names = self.names(
            "cli-targets.example.json",
            self.mod.CLI_TARGETS_PATH,
            self.mod.load_cli_targets,
        )
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        for name in names:
            self.assertIn("| `cli:%s` |" % name, readme)

    def readme_config(self, title, path):
        """Put the entries of a README section into a config file."""
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            section = fh.read().split("\n" + title)[1].split("\n## ")[0]
        [config] = re.findall(r"```json\n(.*?)```", section, re.S)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(config)
        return json.loads(config)

    def test_the_cli_entries_of_the_readme_can_go_on(self):
        config = self.readme_config("## CLI 配置", self.mod.CLI_TARGETS_PATH)
        targets = self.mod.load_cli_targets()
        self.assertEqual([target["name"] for target in targets], ["claude", "codex"])
        self.assertTrue(all("resume" in target for target in targets))
        with open(os.path.join(ROOT, "cli-targets.example.json")) as fh:
            self.assertEqual(config, json.load(fh)[:2])
        self.assertIn("codex://threads/{id}", targets[1]["open"])
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        for item in config:  # Once in the entry, once as the line for an old entry.
            line = '"open": ' + json.dumps(item["open"])
            self.assertEqual(readme.count(line), 2, line)

    def test_the_acp_entries_of_the_readme_are_usable(self):
        self.readme_config("## 不用 Vibe Island", self.mod.ACP_TARGETS_PATH)
        targets = self.mod.load_acp_targets()
        self.assertEqual([target["name"] for target in targets], ["hermes", "antigravity"])

    def test_the_acp_entry_for_codebuddy_in_the_readme_is_usable(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            section = fh.read().split("\n### CodeBuddy Code\n")[1].split("\n### ")[0]
        entries = re.findall(r"`(\{.*?\})`", section)
        self.assertEqual(len(entries), 2)  # One for each language.
        self.assertEqual(entries[0], entries[1])
        with open(self.mod.ACP_TARGETS_PATH, "w", encoding="utf-8") as fh:
            fh.write("[%s]" % entries[0])
        [target] = self.mod.load_acp_targets()
        self.assertEqual((target["name"], target["permission"]), ("codebuddy", "readonly"))
        # The same locks as for cli:codebuddy, except for the mode: here paihuo is asked.
        with open(os.path.join(ROOT, "cli-targets.example.json"), encoding="utf-8") as fh:
            [cli] = [row for row in json.load(fh) if row["name"] == "codebuddy"]
        end = cli["args"].index("--permission-mode")
        self.assertIn("--strict-mcp-config", cli["args"][1:end])
        self.assertEqual(target["args"][1:end], cli["args"][1:end])


class OtherMachine(ServerCase):
    def runTest(self):
        """Only for its server."""


class NodesReadmeTest(ServerCase):
    """The commands of the README for several machines, with a fake ssh."""

    def setUp(self):
        super().setUp()
        self.node = OtherMachine()
        self.node.setUp()
        self.addCleanup(self.node.doCleanups)
        self.home = os.path.join(self.dir, "home")
        tools = os.path.join(self.dir, "tools")
        for path in (os.path.join(self.home, "code", "app"), tools):
            os.makedirs(path)
        os.mkdir(os.path.join(self.home, "Projects"))
        os.symlink(self.node.dir, os.path.join(self.home, "Projects", "paihuo"))
        with open(os.path.join(tools, "ssh"), "w") as fh:
            fh.write('#!/bin/sh\n[ "$1" = tokyo ] && cd "$HOME" && exec sh -c "$2"\n')
        os.chmod(os.path.join(tools, "ssh"), 0o755)
        path = tools + os.pathsep + os.environ["PATH"]
        env = mock.patch.dict(os.environ, {"HOME": self.home, "PATH": path})
        env.start()
        self.addCleanup(env.stop)

    def bash(self, script):
        script = script.replace("127.0.0.1:8977", "127.0.0.1:%d" % self.port)
        done = subprocess.run(
            ["bash", "-c", script], cwd=self.dir, capture_output=True, timeout=30
        )
        self.assertEqual((done.returncode, done.stderr), (0, b""), script)
        return done.stdout.decode("utf-8")

    def test_the_commands_of_the_section(self):
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            section = fh.read().split("\n## 多台机器")[1].split("\n## ")[0]
        _serve, tunnel, copy, check = re.findall(r"```bash\n(.*?)```", section, re.S)
        self.assertIn(" -L 8978:127.0.0.1:8977 tokyo\n", tunnel)
        [config] = re.findall(r"```json\n(.*?)```", section, re.S)

        shutil.copy(os.path.join(ROOT, "nodes.example.json"), self.dir)
        self.assertEqual(self.bash(copy), "")
        names = [node["name"] for node in self.mod.load_nodes()]
        self.assertEqual(names, ["tokyo", "office"])
        [entry] = json.loads(config)
        key_file = os.path.expanduser(entry["token_file"])
        self.assertEqual(os.stat(key_file).st_mode & 0o777, 0o600)

        with open(self.mod.NODES_PATH, "w") as fh:
            json.dump([dict(entry, url="http://127.0.0.1:%d/" % self.node.port)], fh)
        self.assertIn('"tokyo/cli:codex"', check)
        targets, started = self.answers(check.replace("cli:codex", "acp:mock"))
        self.assertEqual(targets["nodes"], {"tokyo": "ok"})
        self.assertEqual(started["node"], "tokyo", started)
        self.assertEqual(self.wait(started["sid"]), "waiting_for_input")
        self.assertEqual(self.result(started["sid"])["result"], "mock acp ok")

    def answers(self, script):
        """The JSON objects that a script prints one after another."""
        text, out = self.bash(script).strip(), []
        while text:
            value, end = json.JSONDecoder().raw_decode(text)
            out.append(value)
            text = text[end:].strip()
        return out


if __name__ == "__main__":
    unittest.main()
