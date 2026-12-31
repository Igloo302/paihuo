"""Run every command of skills/paihuo/SKILL.md against a real server."""

import json
import os
import re
import shlex
import subprocess
import sys
import unittest

from tests.harness import ROOT
from tests.test_cli_tasks import TasksCase

SKILL = os.path.join(ROOT, "skills", "paihuo", "SKILL.md")
WINDOWS = {
    "gemini:web": "gemini_web.py",
    "grokbot:desktop": "experimental/grokbot/grokbot_desktop.py",
    "doubao:desktop": "experimental/doubao/doubao_desktop.py",
}


class SkillTest(TasksCase):
    def setUp(self):
        super().setUp()
        with open(SKILL, encoding="utf-8") as fh:
            self.text = fh.read()
        self.blocks = re.findall(r"^```bash\n(.*?)^```$", self.text, re.S | re.M)
        tools = os.path.join(self.dir, "tools")
        os.mkdir(tools)
        with open(os.path.join(tools, "paihuo"), "w") as fh:
            fh.write("#!/bin/sh\nexec %s %s \"$@\"\n" % tuple(map(shlex.quote, (sys.executable, self.script))))
        os.chmod(os.path.join(tools, "paihuo"), 0o755)
        self.env["PATH"] = tools + os.pathsep + self.env["PATH"]

    def section(self, title):
        return self.text.split("## " + title)[1].split("\n## ")[0]

    def bash(self, command, code=0):
        done = subprocess.run(
            ["bash", "-c", command],
            cwd=self.work,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
        )
        said = done.stdout.decode("utf-8"), done.stderr.decode("utf-8")
        self.assertNotIn(self.secret, "".join(said))
        self.assertEqual(done.returncode, code, (command,) + said)
        return said[0]

    def test_the_head_names_the_skill(self):
        head = re.match(r"---\n(.*?)\n---\n", self.text, re.S).group(1)
        fields = dict(line.split(": ", 1) for line in head.splitlines())
        self.assertEqual(sorted(fields), ["description", "name"])
        self.assertEqual(fields["name"], os.path.basename(os.path.dirname(SKILL)))
        self.assertLessEqual(len(fields["description"]), 1024)

    def test_the_commands_of_the_walk_through(self):
        targets, run, wait = self.blocks
        self.assertIn("acp:mock\n", self.bash(targets))
        self.assertIn("run cli:codex --folder ~/code/app ", run)
        there = os.path.join(self.dir, "workspace", "there")
        os.mkdir(there)
        run = run.replace("~/code/app", there)
        said = json.loads(self.bash(run.replace("cli:codex", "acp:mock")))
        [row] = said["sessions"]
        self.assertEqual((row["result"], said["folder"]), ("mock acp ok", there))
        # The text arrives as it stands there.
        text = re.search(r"<<'TASK'\n(.*?)TASK\n", run, re.S).group(1)
        said = json.loads(self.bash(run.replace("cli:codex", "acp:echo")))
        self.assertIn(text.strip(), self.show(said["sessions"][0]["sid"])["markdown"])
        # Exit code 4, and then the block that waits.
        run = run.replace("cli:codex", "cli:gate").replace("--timeout 100", "--timeout 1")
        label = json.loads(self.bash(run, 4))["run"]
        self.open_gate()
        said = json.loads(self.bash(wait.replace("<run>", label)))
        self.assertEqual(said["sessions"][0]["result"], "gate open")

    def test_the_other_commands(self):
        sid = self.start("acp:mock")
        self.wait(sid)
        commands = re.findall(r"`(paihuo [^`]+)`", self.section("其他操作"))
        self.assertEqual(
            [command.split()[1] for command in commands],
            ["send", "wait", "run", "show", "sessions", "cancel", "stop"],
        )
        for command in commands[:-1]:  # The last one is named as a warning.
            command = command.replace("cli:codex cli:claude", "acp:mock cli:say")
            self.bash(command.replace("<sid>", sid))
        self.assertEqual(self.wait(sid), "done")

    def test_the_fields_and_codes_it_names(self):
        said = json.loads(self.bash("paihuo run cli:say x --json --model m"))
        self.assertIn("ignored", said["sessions"][0])
        with open(os.path.join(ROOT, "paihuo_tasks.py"), encoding="utf-8") as fh:
            code = fh.read()
        for word in ("task_failed", "needs_input", "no_conclusion", "attention", "truncated"):
            self.assertIn("`%s`" % word, self.section("派一个活"))
            self.assertIn('"%s"' % word, code)

    def test_what_to_ask_the_user_first(self):
        text = self.section("先问用户")
        self.assertIn("没有明说要做，就先问，同意了再做", text)
        for target in WINDOWS:
            self.assertIn("第一次派给 " + "、".join("`%s`" % name for name in WINDOWS), text)
            path = os.path.join(ROOT, WINDOWS[target])
            with open(path, encoding="utf-8") as fh:
                self.assertEqual("without debug port" in fh.read(), target != "gemini:web", path)

    def test_the_key_does_not_show_in_the_mcp_config(self):
        """bash() looks for it in all that a command says."""
        text = self.section("先问用户")
        self.assertIn("`paihuo mcp-config` 一定要加 `--json`", text)
        said = json.loads(self.bash("paihuo mcp-config --client claude-code --json"))
        self.assertIn("<PAIHUO_API_KEY>", json.dumps(said["config"]))
        self.assertIn("api-key.txt", said["clients"]["claude-code"]["cli_command"])
        with self.assertRaises(AssertionError):
            self.bash("paihuo mcp-config --client claude-code")
        with self.assertRaises(AssertionError):
            self.bash("paihuo mcp-config --client claude-code --json --include-token")

    def test_the_limits_it_names_are_those_of_the_code(self):
        """An open issue stands behind each but the last: when it is closed, the line can go."""
        limits = re.findall(r"^- .+", self.section("现在做不到的"), re.M)
        self.assertEqual(
            [re.findall(r"#\d+", limit) for limit in limits],
            [["#100"], ["#81"], ["#103"], ["#99"], ["#97"], []],
        )
        for name in ("ACP_TURN_HARD_SEC", "CLI_TURN_HARD_SEC", "REMOTE_TURN_SEC"):
            self.assertIn("默认最多 %d 秒" % getattr(self.mod, name), limits[0])
        self.assertIn("连续 %d 秒没有动静" % self.mod.ACP_TURN_SILENCE_SEC, limits[0])
        options = [{"optionId": kind, "kind": kind} for kind in ("allow_once", "reject_once")]
        for permission, word, kind in (("readonly", "拒绝", "reject_once"), ("work", "同意", "allow_once")):
            self.assertIn("写 `%s` 的一律%s" % (permission, word), limits[1])
            self.assertEqual(self.mod.pick_permission_option(options, permission), kind)
        self.assertIn("一次只能做一个活，`doubao:desktop` 不能接着说", limits[-1])
        self.assertEqual(self.mod.GEMINI_MAX_CONCURRENT, 1)
        for name in ("grokbot", "doubao"):
            with open(os.path.join(ROOT, "experimental", name, "plugin.json"), encoding="utf-8") as fh:
                plugin = json.load(fh)
            self.assertEqual((plugin["concurrent"], plugin.get("multi_turn", True)), (1, name != "doubao"))

    def test_every_wait_has_a_limit(self):
        """Without one, a caller with a limit of its own is cut off and hears nothing."""
        for name in ("run", "wait", "send"):
            commands = re.findall(r"^paihuo %s .+|`paihuo %s [^`]+`" % (name, name), self.text, re.M)
            self.assertTrue(commands, name)
            for command in commands:
                self.assertIn("--timeout 100 --json", command)

    def test_the_errors_in_the_table_exist(self):
        with open(os.path.join(ROOT, "paihuo.py"), encoding="utf-8") as fh:
            code = fh.read()
        messages = re.findall(r"^\| `([^`]+)`", self.section("出错时"), re.M)
        self.assertEqual(len(messages), 5)
        for message in messages:
            self.assertIn(message, code)

    def test_what_else_is_written_about_the_commands(self):
        """In AGENTS.md and llms.txt too, `run` is what to wait for: there may be no sid.

        And zsh takes a # behind a command for one more word.
        """
        for name in ("AGENTS.md", "llms.txt", "README.md", "README_zh.md"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as fh:
                text = fh.read()
            if "README" not in name:
                self.assertIn("<bin_path> wait <run> --timeout 100 --json", text)
            for block in re.findall(r"^```bash\n(.*?)^```$", text, re.S | re.M):
                for line in block.splitlines():
                    self.assertNotRegex(line, r"^paihuo .* # ", name)

    def test_the_way_without_a_command(self):
        """Somebody who can only send HTTP reads nothing but this section."""
        text = self.section("不在这台电脑上，或只能发 HTTP 时").replace("cli:codex", "acp:mock").replace("~/code/app", self.work)
        requests = re.findall(r"`(GET|POST) (/[^` ]+)(?: ({[^`]+}))?`", text)
        self.assertEqual(
            [path.split("?")[0] for _method, path, _body in requests],
            ["/targets", "/start", "/wait", "/show", "/send", "/stop"],
        )
        sid, answers = "", []
        for method, path, body in requests:
            body = json.loads(body.replace("<sid>", sid)) if body else None
            status, answer = self.call(method, path.replace("<sid>", sid), body)
            self.assertEqual((status, answer.get("exit_code", 0)), (200, 0), path)
            sid = sid or answer.get("sid") or ""
            answers.append(answer)
        self.assertEqual((answers[2]["timed_out"], answers[3]["result"]), (False, "mock acp ok"))


if __name__ == "__main__":
    unittest.main()
