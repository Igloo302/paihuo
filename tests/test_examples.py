"""The example configs are copied as they are, so every entry has to load."""

import json
import os
import shutil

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
