"""Run every command of skills/paihuo/SKILL.md against a real server."""

import json
import os
import re
import subprocess
import unittest

from tests.harness import ROOT, ServerCase

SKILL = os.path.join(ROOT, "skills", "paihuo", "SKILL.md")


class SkillTest(ServerCase):
    def setUp(self):
        super().setUp()
        with open(SKILL, encoding="utf-8") as fh:
            self.text = fh.read()
        self.blocks = re.findall(r"^```bash\n(.*?)^```$", self.text, re.S | re.M)
        self.setup, self.health, *self.steps = self.blocks

    def adapt(self, script):
        """Point the script at the server of this test, as its reader would."""
        script = script.replace("127.0.0.1:8977", "127.0.0.1:%d" % self.port)
        return re.sub(r"(?m)^PAIHUO_DIR=.*$", "PAIHUO_DIR='%s'" % self.dir, script)

    def bash(self, command, env=None):
        done = subprocess.run(
            ["bash", "-c", self.adapt(self.setup) + self.adapt(command)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=30,
        )
        self.assertEqual((done.returncode, done.stderr), (0, b""), command)
        return done.stdout.decode("utf-8")

    def ask(self, command):
        payload = json.loads(self.bash(command))
        self.assertNotIn("error", payload, command)
        return payload

    def test_the_head_names_the_skill(self):
        head = re.match(r"---\n(.*?)\n---\n", self.text, re.S).group(1)
        fields = dict(line.split(": ", 1) for line in head.splitlines())
        self.assertEqual(sorted(fields), ["description", "name"])
        self.assertEqual(fields["name"], os.path.basename(os.path.dirname(SKILL)))
        self.assertLessEqual(len(fields["description"]), 1024)

    def test_the_commands_of_the_walk_through(self):
        work = os.path.join(self.dir, "workspace", "app")
        os.makedirs(work)
        self.mod.FOLDER_ROOTS = [self.dir]
        targets, start, wait, show = self.steps
        self.assertEqual(json.loads(self.bash(self.health))["status"], "ok")
        self.assertIn('"id": "acp:mock"', self.ask(targets)["stdout"])
        self.assertIn('"cli:codex"', start)
        start = start.replace("cli:codex", "acp:mock").replace("~/code/app", work)
        sid = self.ask(start)["sid"]
        self.assertEqual(self.mod.load_registry()["sessions"][sid]["folder"], work)
        done = self.ask(wait.replace("<sid>", sid))
        self.assertEqual((done["activity"], done["timed_out"]), ("waiting_for_input", False))
        found = self.ask(show.replace("<sid>", sid))
        self.assertEqual((found["found"], found["result"]), (True, "mock acp ok"))

    def test_the_commands_of_the_table(self):
        sid = self.start("mock", run="batch")
        self.wait(sid)
        table = self.text.split("## 其他操作")[1].split("\n## ")[0]
        commands = re.findall(r"`(paihuo [^`]+)`", table)
        self.assertEqual(
            [re.search(r"/\w+", command).group() for command in commands],
            ["/send", "/wait", "/sessions", "/stop", "/archive"],
        )
        for command in commands:
            command = command.replace("<sid>", sid).replace("<名字>", "batch")
            self.assertEqual(self.ask(command).get("exit_code", 0), 0, command)
        self.assertEqual(self.wait(sid), "done")

    def test_the_errors_in_the_table_exist(self):
        table = self.text.split("## 出错时")[1].split("\n## ")[0]
        with open(os.path.join(ROOT, "paihuo.py"), encoding="utf-8") as fh:
            code = fh.read()
        messages = re.findall(r"^\| \d+ `([^`]+)`", table, re.M)
        self.assertEqual(len(messages), 9)
        for message in messages:
            for part in message.split("…"):
                self.assertIn(part.strip(), code)

    def test_the_key_is_not_in_the_arguments_of_curl(self):
        """Other users of the computer can see the arguments of a process."""
        tools = os.path.join(self.dir, "tools")
        os.mkdir(tools)
        with open(os.path.join(tools, "curl"), "w") as fh:
            fh.write('#!/bin/sh\necho "$@"\ncat "$3"\n')
        os.chmod(os.path.join(tools, "curl"), 0o755)
        env = dict(os.environ, PATH=tools + os.pathsep + os.environ["PATH"])
        arguments, config = self.bash("paihuo /targets", env).split("\n", 1)
        self.assertNotIn(self.mod.API_KEY, arguments)
        self.assertIn("Bearer " + self.mod.API_KEY, config)


if __name__ == "__main__":
    unittest.main()
