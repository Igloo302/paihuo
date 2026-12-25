"""paihuo targets, run, wait, show, send, sessions and cancel, as a user calls them.

Every command is a process of its own that talks to a real server. How it finds
the service, and what it says if there is none, is in test_cli_tasks_service.py.
"""

import json
import os
import pty
import re
import shutil
import signal
import subprocess
import sys
import time
import unittest
from unittest import mock

import paihuo_tasks
from tests.harness import ROOT, PluginCase, ServerCase
from tests.stub_a2a import RemoteCase, a_task
from tests.test_nodes import NodeCase

FIRST = "import os, sys, time\ntext = sys.argv[1].split('\\n')[0]\n"  # Without the wish for RESULT.
SAY = FIRST + "print('RESULT: ' + text)\n"
GATE = FIRST + (
    "for _ in range(1200):\n"
    "    if os.path.exists(%r):\n"
    "        break\n"
    "    time.sleep(0.05)\n"
    "print('RESULT: gate open')\n"
)
SHORT = re.compile(r"(?:[a-z]+/)?(?:cli|acp|a2a)-[0-9a-f]{8}")
WHOLE = re.compile(r"(?:[a-z]+/)?(?:cli|acp|a2a)-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
LABEL = re.compile(r"run-[0-9a-f]{12}-\d+")


class Command(object):
    """Calls the command that is in `folder`. For a TestCase."""

    def set_up_command(self, folder, port, key, home, cwd):
        for name in ("paihuo_cli.py", "paihuo_tasks.py"):
            shutil.copy(os.path.join(ROOT, name), folder)
        self.script = os.path.join(folder, "paihuo_cli.py")
        self.secret = key
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("PAIHUO_")}
        self.env.update(HOME=home, PAIHUO_PORT=str(port), PYTHONDONTWRITEBYTECODE="1")
        self.cwd = cwd

    def paihuo(self, *args, stdin=None, cwd=None, code=0, **env):
        """Returns (stdout, stderr). No output may hold the key."""
        done = subprocess.run(
            [sys.executable, self.script] + list(args),
            cwd=cwd or self.cwd,
            env=dict(self.env, **env),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
            **({"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin})
        )
        out, err = done.stdout.decode("utf-8"), done.stderr.decode("utf-8")
        self.assertNotIn(self.secret, out + err)
        self.assertEqual(done.returncode, code, (args, out, err))
        return out, err

    def json(self, *args, **options):
        """The one line of --json. Nothing else is said, not on stderr either."""
        out, err = self.paihuo(*(args + ("--json",)), **options)
        self.assertEqual((out.count("\n"), out[-1:], err), (1, "\n", ""), (args, out))
        said = json.loads(out)
        code = options.get("code", 0)
        self.assertEqual((said["ok"], said["exit_code"]), (code == 0, code), said)
        return said

    def popen(self, *args):
        """The command, still running. Its output goes to files."""
        out, err = (open(os.path.join(self.cwd, n), "w+b") for n in ("out", "err"))
        self.addCleanup(out.close)
        self.addCleanup(err.close)
        proc = subprocess.Popen(
            [sys.executable, self.script] + list(args),
            cwd=self.cwd,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=out,
            stderr=err,
            # Tests that a script runs in the background ignore Ctrl-C.
            preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
        )
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)

        def said():
            texts = []
            for fh in (out, err):
                with open(fh.name, encoding="utf-8") as text:
                    texts.append(text.read())
            self.assertNotIn(self.secret, "".join(texts))
            return texts

        return proc, said

    def soon(self, func, limit=20):
        deadline = time.monotonic() + limit
        while not func():
            self.assertLess(time.monotonic(), deadline, "it did not happen")
            time.sleep(0.02)


class TasksCase(Command, ServerCase):
    def setUp(self):
        super().setUp()
        lock = self.mod.lock_folder()  # As main() does; the harness does not call it.
        self.addCleanup(lock.close)
        self.mod.FOLDER_ROOTS = [self.dir]
        self.work = os.path.join(self.dir, "workspace", "app")
        os.makedirs(self.work)
        self.set_up_command(self.dir, self.port, self.mod.API_KEY, self.dir, self.work)
        self.gate = os.path.join(self.dir, "gate")
        self.addCleanup(self.open_gate)
        self.add_cli("say", SAY)
        self.add_cli("gate", GATE % self.gate)

    def add_cli(self, name, code, **fields):
        path = os.path.join(self.dir, "cli-targets.json")
        with open(path, encoding="utf-8") as fh:
            entries = json.load(fh)
        script = os.path.join(self.dir, "cli-%d.py" % len(entries))
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(code)
        entry = {"name": name, "cmd": sys.executable, "args": [script, "{prompt}"]}
        entry["extract"] = "last-line"
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(entries + [dict(entry, **fields)], fh)

    def open_gate(self):
        with open(self.gate, "w"):
            pass

    def entries(self):
        """The sessions in the order in which they began."""
        return list(self.mod.load_registry()["sessions"].items())

    def activity(self, sid):
        return self.mod.lookup_local_session_row(sid)["activity"]


class WordsTest(TasksCase):
    """What is on the command line. Nothing here may reach the server."""

    def test_options_may_stand_anywhere(self):
        table = (
            (["a:b", "x"], ["a:b", "x"], {}),
            (["--folder", "/f", "a:b", "x"], ["a:b", "x"], {"folder": "/f"}),
            (["a:b", "--model", "m", "c:d", "x"], ["a:b", "c:d", "x"], {"model": "m"}),
            (["a:b", "x", "--effort=low", "--json"], ["a:b", "x"], {"effort": "low", "json": True}),
            (["a:b", "-", "--timeout", "5"], ["a:b", "-"], {"timeout": "5"}),
            (["a:b", "x", "--no-wait"], ["a:b", "x"], {"no_wait": True}),
            (["a:b", "- one\n- two"], ["a:b", "- one\n- two"], {}),
            (["a:b", "--fix the bug"], ["a:b", "--fix the bug"], {}),
            (["a:b", "--json 是什么"], ["a:b", "--json 是什么"], {"json": False}),
            (["a:b", "--", "--json"], ["a:b", "--json"], {"json": False}),
            (["--model", "m", "a:b", "--", "-x"], ["a:b", "-x"], {"model": "m"}),
        )
        for argv, words, options in table:
            args = paihuo_tasks.read_args("run", argv)
            self.assertEqual(args.words, words, argv)
            for name, value in options.items():
                self.assertEqual(getattr(args, name), value, argv)

    def test_a_text_that_is_an_option(self):
        self.assertEqual(self.paihuo("run", "cli:say", "--", "--json")[0], "--json\n")
        # It was in quotes, so nobody can guess what is wrong.
        for args in (("run", "cli:say", "-修复"), ("send", "cli-123456", "-修复")):
            _out, err = self.paihuo(*args, code=2)
            self.assertIn("任务内容以 - 开头时，在它前面写 --：", err)
        self.assertNotIn("任务内容", self.paihuo("wait", "-x", code=2)[1])

    def test_wrong_commands(self):
        run = ("run", "cli:say")
        table = (
            (("run",), "要写目标和任务内容"),
            (run, "要写目标和任务内容"),
            (run + ("cli:gate",), "cli:gate 像是目标"),
            (run + ("tokyo/cli:gate",), "tokyo/cli:gate 像是目标"),
            (("run", "x", "acp:ok"), "acp:ok 像是目标"),
            (run + ("x", "--no-wait", "--timeout", "5"), "不能一起用"),
            (run + ("x", "--timeout", "10m"), "--timeout 要写秒数，从 1 起，不是 '10m'。"),
            (run + ("x", "--timeout", "0"), "--timeout 要写秒数"),
            (run + ("x", "--timeout=-1"), "--timeout 要写秒数"),
            (run + ("x", "--timeout", "１"), "--timeout 要写秒数"),
            (run + ("x", "--timeout", "9" * 400), "--timeout 要写秒数"),
            (("run",) + ("cli:say",) * 33 + ("x",), "一次最多 32 个"),
            (run + ("",), "任务内容是空的。"),
            (run + (" \n",), "任务内容是空的。"),
            (run + ("-",), "任务内容是空的。"),
            (run + ("-修复",), "-修复"),
            (run + ("x", "--dir", "/y"), "--dir"),
            (run + ("x", "--port", "1"), "--port"),
            (run + ("x", "--time", "5"), "--time"),  # No abbreviations.
            (run + ("x", "--folder"), "--folder"),
            (run + ("x", "--folder", ""), "--folder 后面是空的。"),
            (("wait",), "要写 sid"),
            (("wait", ""), "要写 sid"),
            (("wait", "run-0123456789ab", "cli-123456"), "run-… 只能单独写"),
            (("wait",) + ("cli-123456",) * 33, "一次最多 32 个"),
            (("wait", "cli-123456", "--timeout", "x"), "--timeout 要写秒数"),
            (("wait", "cli-123456", "--no-wait"), "--no-wait"),
            (("show",), "要写一个 sid"),
            (("show", "cli-123456", "cli-234567"), "要写一个 sid"),
            (("show", " "), "要写一个 sid"),
            (("send", "cli-123456"), "要写一个 sid 和要说的话"),
            (("send", "cli-123456", "two", "words"), "要写一个 sid 和要说的话"),
            (("send", "", "x"), "要写一个 sid 和要说的话"),
            (("send", "cli-123456", ""), "任务内容是空的。"),
            (("send", "cli-123456", "x", "--no-wait", "--timeout", "1"), "不能一起用"),
            (("sessions", "-n", "0"), "-n"),
            (("sessions", "-n", "x"), "-n"),
            (("sessions", "x"), "sessions"),
            (("targets", "x"), "targets"),
            (("cancel",), "要写 sid"),
            (("cancel", ""), "要写 sid"),
            (("cancel", "run-0123456789ab", "cli-123456"), "run-… 只能单独写"),
        )
        with mock.patch.object(self.mod.Handler, "_guard") as asked:
            for args, words in table:
                out, err = self.paihuo(*args, code=2)
                self.assertEqual(out, "", args)
                self.assertIn(words, err, args)
                self.assertIn("用法：paihuo " + args[0], err, args)
                said = self.json(*args, code=2) if "--folder" != args[-1] else None
                if said:
                    self.assertEqual((said["code"], said["command"]), ("invalid_args", args[0]))
                    self.assertIn(words, said["message"], args)
        self.assertEqual(asked.call_count, 0)

    def test_a_text_without_quotes_starts_nothing(self):
        for words, stranger in (
            (("cli:say", "修", "这个", "bug"), "修"),
            (("cli:say", "https://example.com/a", "总结一下"), "https://example.com/a"),
            (("cli:say", "auto-claude", "x"), "auto-claude"),
            (("cli:say", "fix:", "the bug"), "fix:"),
            # These look like targets.
            (("cli:say", "fix:typo", "在 README 里"), "fix:typo"),
            (("cli:say", "localhost:3000", "打不开了"), "localhost:3000"),
            (("cli:say", "src/app.py:12", "x"), "src/app.py:12"),
        ):
            _out, err = self.paihuo("run", *words, code=2)
            self.assertIn("没有目标 %s。任务内容要放在引号里" % stranger, err)
            self.assertIn("paihuo targets", err)
            self.assertEqual(self.json("run", *words, code=2)["code"], "invalid_args")
        self.assertEqual(self.entries(), [])

    def test_a_target_with_an_unusual_name(self):
        self.add_cli("我的 agent", SAY)
        self.assertEqual(self.paihuo("run", "cli:我的 agent", "x")[0], "x\n")

    def test_a_target_that_is_switched_off(self):
        """The service says why it is not there. That must not end as a word of a text."""
        with mock.patch.dict(os.environ, PAIHUO_EXPERIMENTAL="0"):
            out, _err = self.paihuo("run", "gemini:web", "cli:say", "x", code=1)
        self.assertIn("[失败] gemini:web  FAIL ", out)
        self.assertRegex(out, r"\[完成\] cli:say  \S+  x\n")

    def test_the_text_from_standard_input(self):
        text = "第一行 \"引号\" \\n $HOME\n第二行\n"
        for data in (text.encode("utf-8"), b"\xef\xbb\xbf" + text.encode("utf-8")):
            out, _err = self.paihuo("run", "cli:say", "-", stdin=data)
            self.assertEqual(out, text.split("\n")[0] + "\n")
        _out, err = self.paihuo("run", "cli:say", "-", stdin=b"\xc4\xe3\xba\xc3", code=2)
        self.assertIn("标准输入不是 UTF-8 文本。", err)
        self.paihuo("run", "cli:say", "-", stdin=b"\xef\xbb\xbf \n", code=2)
        # What looks like a target is one more text here.
        self.assertEqual(self.paihuo("run", "cli:say", "-", stdin=b"cli:x")[0], "cli:x\n")

    def test_a_text_that_is_too_long(self):
        data = b"a" * (paihuo_tasks.BODY_MAX - 100)
        _out, err = self.paihuo("run", "cli:say", "-", stdin=data, code=2)
        self.assertRegex(err, r"任务内容太长（100\d{4} 字节，最多约 1000000）")
        self.assertIn("在任务里写它的路径", err)
        self.assertEqual(self.entries(), [])
        _out, err = self.paihuo("send", "cli-123456", "-", stdin=data + b"a" * 100, code=2)
        self.assertIn("任务内容太长", err)
        self.assertEqual(paihuo_tasks.BODY_MAX, self.mod.BODY_MAX)

    def test_broken_bytes_in_an_argument(self):
        """As on standard input: an agent would work on something else."""
        broken = os.fsdecode(b"bad \xff byte")
        for args in (("run", "cli:say", broken), ("send", "cli-123456", broken), ("show", broken)):
            self.assertIn("命令行里有不是 UTF-8 的文字。", self.paihuo(*args, code=2)[1])
        self.assertEqual(self.entries(), [])
        self.assertEqual(self.paihuo("run", "cli:say", "is \ufffd")[0], "is \ufffd\n")

    def test_help(self):
        out, err = self.paihuo("run", "--help")
        self.assertEqual(err, "")
        for name in paihuo_tasks.COMMANDS:
            self.assertIn("paihuo " + name, out)
            self.assertEqual(self.paihuo(name, "--help")[0], out)
        for word in ("--folder", "--model", "--effort", "--timeout", "--no-wait", "--json"):
            self.assertIn(word, out)
        for code in (0, 1, 2, 3, 4, 130):
            self.assertRegex(out, r"(?m)^  %d  +\S" % code)
        self.assertRegex(out, r"--no-wait .*\n.*只有一个目标时.*最多 60 秒")
        said = self.json("cancel", "--help")
        self.assertEqual((said["command"], said["usage"] + "\n"), ("help", out))


class RunTest(TasksCase):
    def test_one_target_prints_only_its_conclusion(self):
        out, err = self.paihuo("run", "cli:say", "all is well")
        self.assertEqual(out, "all is well\n")
        [(sid, entry)] = self.entries()
        self.assertIn("[派出] cli:say  %s\n" % sid[:12], err)
        self.assertNotIn("[完成]", err)
        self.assertTrue(LABEL.fullmatch(entry["run"]), entry)
        said = self.json("run", "cli:say", "all is well")
        self.assertEqual((said["command"], said["folder"]), ("run", self.work))
        self.assertTrue(LABEL.fullmatch(said["run"]), said)
        [row] = said["sessions"]
        self.assertTrue(WHOLE.fullmatch(row["sid"]), row)
        self.assertEqual(
            (row["id"], row["target"], row["status"], row["result"]),
            ("t1", "cli:say", "ok", "all is well"),
        )
        for name in ("counts", "summary", "max_concurrent", "code", "message", "hints"):
            self.assertNotIn(name, said)

    def test_a_long_conclusion_with_several_lines_is_whole(self):
        text = "first line\nsecond line\n" + "x" * 400
        self.add_cli("multi", "print(%r)" % json.dumps({"r": text}), extract="json-field:r")
        self.assertEqual(self.paihuo("run", "cli:multi", "x")[0], text + "\n")
        self.assertEqual(self.json("run", "cli:multi", "x")["sessions"][0]["result"], text)
        # Among others it is one line.
        out, _err = self.paihuo("run", "cli:multi", "cli:say", "x")
        self.assertEqual(out.count("\n"), 2)
        self.assertIn("  first line second line xxx", out)

    def test_no_conclusion(self):
        out, err = self.paihuo("run", "acp:silent", "x")
        self.assertEqual(out, "")
        [(sid, _entry)] = self.entries()
        self.assertIn("[完成] 没有结论行，看全文：paihuo show %s\n" % sid[:12], err)
        self.assertEqual(self.json("run", "acp:silent", "x")["sessions"][0]["result"], "")

    def test_failed_tasks(self):
        self.add_cli("softfail", "print('RESULT: FAIL two tests')")
        for target, line, why in (
            ("cli:fail", "FAIL exit 4: stub: no credit left", ""),
            ("cli:softfail", "FAIL two tests", ""),
            ("cli:nope", "FAIL unknown cli target", "没有这个目标，能派给谁：paihuo targets"),
            # The line alone does not say it.
            ("acp:crash", "FAIL acp start failed", "missing credentials"),
        ):
            out, err = self.paihuo("run", target, "x", code=1)
            self.assertEqual(out, line + "\n")
            if why:
                self.assertRegex(err, r"\[失败\] %s：[^\0]*%s" % (target, re.escape(why)))
            else:
                self.assertNotIn("[失败]", err)
            said = self.json("run", target, "x", code=1)
            self.assertEqual((said["code"], said["message"]), ("task_failed", "有任务没有做成。"))
            self.assertEqual(said["sessions"][0]["result"], line)
            self.assertEqual(any(why in hint for hint in said["hints"]), "paihuo" in why, said)

    def test_the_agent_may_use_the_words_of_an_error(self):
        """Only what paihuo says is explained, not the conclusion of an agent."""
        self.add_cli("words", "print('RESULT: FAIL folder must be empty')")
        _out, err = self.paihuo("run", "cli:words", "x", code=1)
        self.assertNotIn("[失败]", err)

    def test_several_targets(self):
        names = ["cli:say", "cli:fail", "cli:nope", "acp:silent", "cli:say"]
        out, err = self.paihuo("run", *(names + ["hello"]), code=1)
        lines = out.splitlines()
        self.assertEqual(len(lines), 5, out)
        self.assertRegex(lines[0], r"^\[完成\] cli:say  cli-[0-9a-f]{8}  hello$")
        self.assertRegex(lines[1], r"^\[失败\] cli:fail  cli-[0-9a-f]{8}  FAIL exit 4: stub: ")
        self.assertEqual(lines[2], "[失败] cli:nope  FAIL unknown cli target")
        sid = SHORT.search(lines[3]).group()
        self.assertEqual(lines[3], "[完成] acp:silent  %s  没有结论行，看全文：paihuo show %s" % (sid, sid))
        self.assertNotEqual(lines[4], lines[0])  # Two tries of one task.
        self.assertRegex(lines[4], r"^\[完成\] cli:say  cli-[0-9a-f]{8}  hello$")
        self.assertIn("[失败] cli:nope：没有这个目标", err)
        said = self.json("run", *(names + ["hello"]), code=1)
        self.assertEqual([row["target"] for row in said["sessions"]], names)
        self.assertEqual(
            [row["status"] for row in said["sessions"]], ["ok", "failed", "failed", "ok", "ok"]
        )
        self.assertEqual(len({entry["run"] for _sid, entry in self.entries()}), 2)

    def test_more_targets_than_slots(self):
        proc, said = self.popen("run", *(["cli:gate"] * 4 + ["cli:say", "x"]))
        self.soon(lambda: "[排队] cli:say\n" in said()[1])
        self.open_gate()
        self.assertEqual(proc.wait(30), 0, said())
        out, err = said()
        self.assertRegex(out.splitlines()[-1], r"^\[完成\] cli:say  cli-[0-9a-f]{8}  x$")
        self.assertRegex(err, r"\[派出\] cli:say  cli-[0-9a-f]{8}\n")

    def test_a_finished_acp_session_does_not_keep_its_slot(self):
        for number in range(5):
            self.assertEqual(self.paihuo("run", "acp:ok", "x")[0], "ok 1\n", number)

    def test_the_folder_of_a_task(self):
        def ran_in(*options, **where):
            out, err = self.paihuo("run", "acp:cwd", "x", *options, **where)
            return out.rstrip("\n"), err

        place, err = ran_in()
        self.assertEqual(place, self.work)
        self.assertEqual(err.count("目录："), 1)
        self.assertIn("目录：%s\n" % self.work, err)
        above, work = os.path.split(self.work)
        self.assertEqual(ran_in("--folder", "..")[0], above)
        self.assertEqual(ran_in("--folder", work, cwd=above)[0], self.work)
        self.assertEqual(ran_in("--folder", "~/workspace/app", cwd="/")[0], self.work)
        for nowhere in ("/", self.dir):  # HOME is self.dir.
            place, err = ran_in(cwd=nowhere)
            self.assertEqual(place, above)
            self.assertIn("目录：没有指定，在 paihuo 的 workspace 里做\n", err)
        self.assertIsNone(self.json("run", "acp:cwd", "x", cwd="/")["folder"])

    def test_a_folder_that_is_not_allowed(self):
        self.mod.FOLDER_ROOTS = [self.work]
        out, err = self.paihuo("run", "cli:say", "x", cwd=ROOT, code=1)
        self.assertTrue(out.startswith("FAIL folder is not allowed"), out)
        # An agent must not choose another one on its own.
        self.assertIn("[失败] cli:say：paihuo 不让用这个目录，由用户决定：", err)
        self.assertIn("--folder", err)
        _out, err = self.paihuo("run", "cli:say", "x", "--folder", "gone", code=1)
        self.assertIn("目录不存在", err)

    def test_the_folder_we_stand_in_is_gone(self):
        gone = os.path.join(self.dir, "gone")
        os.mkdir(gone)
        command = 'cd "$0" && rmdir "$0" && exec "$@"'
        done = subprocess.run(
            ["/bin/sh", "-c", command, gone, sys.executable, self.script, "run", "cli:say", "x"],
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
        )
        self.assertEqual(done.returncode, 2, done)
        self.assertIn("现在所在的目录已经不在了", done.stderr.decode("utf-8"))
        self.assertEqual(self.entries(), [])

    def test_options_that_a_target_does_not_use(self):
        _out, err = self.paihuo("run", "cli:say", "x", "--model", "big", "--effort", "low")
        self.assertIn("[注意] cli:say 用不上：--model、--effort\n", err)
        said = self.json("run", "cli:say", "x", "--model", "big")
        self.assertEqual(said["sessions"][0]["ignored"], ["model"])
        # Without the wait too.
        said = self.json("run", "cli:say", "x", "--model", "big", "--no-wait")
        self.assertEqual(said["sessions"][0]["ignored"], ["model"])
        label = self.paihuo("run", "cli:say", "cli:say", "x", "--effort", "low", "--no-wait")[0]
        err = self.paihuo("wait", label.strip())[1]
        self.assertEqual(err, "[注意] cli:say 用不上：--effort\n" * 2)

    def test_no_wait(self):
        out, err = self.paihuo("run", "cli:gate", "x", "--no-wait")
        [(sid, _entry)] = self.entries()
        self.assertEqual(out, sid + "\n")
        self.assertIn("paihuo wait " + sid[:12], err)
        self.assertEqual(self.activity(sid), "processing")
        out, err = self.paihuo("run", "cli:say", "cli:gate", "acp:ok", "x", "--no-wait")
        self.assertTrue(LABEL.fullmatch(out.rstrip("\n")), out)
        self.assertIn("派出了 3 个。等结果：paihuo wait " + out, err)
        self.open_gate()
        self.assertEqual(self.paihuo("wait", sid)[0], "gate open\n")
        self.assertEqual(self.paihuo("wait", out.rstrip("\n"))[0].count("[完成]"), 3)

    def test_no_wait_as_json(self):
        said = self.json("run", "cli:gate", "x", "--no-wait")
        [row] = said["sessions"]
        self.assertEqual(sorted(row), ["sid", "status", "target"])
        self.assertTrue(WHOLE.fullmatch(row["sid"]), row)
        self.assertTrue(LABEL.fullmatch(said["run"]), said)
        said = self.json("run", "cli:say", "cli:gate", "x", "--no-wait")
        self.assertEqual([row["target"] for row in said["sessions"]], ["cli:say", "cli:gate"])
        self.assertEqual(sorted(said["sessions"][0]), ["sid", "status", "target"])

    def test_no_wait_and_no_start(self):
        out, err = self.paihuo("run", "cli:nope", "x", "--no-wait", code=1)
        self.assertEqual(out, "FAIL unknown cli target\n")
        self.assertIn("[失败] cli:nope：没有这个目标", err)
        self.assertEqual(self.json("run", "cli:nope", "x", "--no-wait", code=1)["code"], "task_failed")

    def test_no_wait_for_a_free_slot(self):
        """It says that the task waits in line, and has the sid in the end."""
        label = self.paihuo("run", *(["cli:gate"] * 4 + ["x", "--no-wait"]))[0].strip()
        self.soon(lambda: len(self.entries()) == 4)
        proc, said = self.popen("run", "cli:say", "x", "--no-wait")
        self.soon(lambda: "[排队] cli:say\n" in said()[1])
        self.open_gate()
        self.assertEqual(proc.wait(30), 0, said())
        self.assertEqual(said()[0], self.entries()[4][0] + "\n")
        self.paihuo("wait", label)

    def test_a_task_that_has_not_begun(self):
        """Its tasks have all slots, and this one waits in line."""
        label = self.paihuo("run", *(["cli:gate"] * 4 + ["x", "--no-wait"]))[0].strip()
        self.soon(lambda: len(self.entries()) == 4)
        out, err = self.paihuo("run", "cli:say", "x", "--timeout", "1", code=4)
        self.assertEqual(out, "")
        self.assertRegex(err, "时间到了，任务还没开始。接着等：paihuo wait run-")
        said = self.json("run", "cli:say", "cli:say", "x", "--timeout", "1", code=4)
        self.assertEqual(said["message"], "时间到了，任务还没开始。")
        self.assertEqual([row["sid"] for row in said["sessions"]], [None, None])
        out, _err = self.paihuo("wait", said["run"], "--timeout", "1", code=4)
        self.assertEqual(out, "[排队] cli:say  还没开始\n" * 2)
        self.open_gate()
        self.paihuo("wait", said["run"])
        self.paihuo("wait", label)

    def test_nobody_reads_the_conclusion(self):
        """Quiet, but the exit code does not say that all is done."""
        command = '"$@" | exec 0<&-; echo "${PIPESTATUS[0]}"'
        done = subprocess.run(
            ["bash", "-c", command, "x", sys.executable, self.script, "run", "cli:say", "x", "--json"],
            cwd=self.work,
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
        )
        self.assertEqual((done.stdout, done.stderr), (b"1\n", b""))

    def test_the_time_is_up(self):
        began = time.monotonic()
        out, err = self.paihuo("run", "cli:gate", "x", "--timeout", "2", code=4)
        self.assertGreater(time.monotonic() - began, 1.9)
        [(sid, _entry)] = self.entries()
        self.assertEqual(out, "")
        # With the same limit: whoever set it has one of its own.
        self.assertIn("时间到了，任务还在做。接着等：paihuo wait %s --timeout 2\n" % sid[:12], err)
        self.assertEqual(self.activity(sid), "processing")
        self.open_gate()
        self.assertEqual(self.paihuo("wait", sid[:12])[0], "gate open\n")

    def test_a_task_that_runs_counts_more_than_a_failed_one(self):
        out, err = self.paihuo("run", "cli:gate", "cli:fail", "x", "--timeout", "2", code=4)
        lines = out.splitlines()
        self.assertRegex(lines[0], r"^\[在做\] cli:gate  cli-[0-9a-f]{8}  已经 \d+ 秒$")
        self.assertRegex(lines[1], r"^\[失败\] cli:fail  cli-[0-9a-f]{8}  FAIL exit 4")
        label = re.search(r"paihuo wait (run-\S+)", err).group(1)
        said = self.json("wait", label, "--timeout", "1", code=4)
        self.assertEqual((said["code"], said["run"]), ("still_running", label))
        self.assertEqual(said["hints"], ["接着等：paihuo wait %s --timeout 1" % label])
        self.open_gate()
        self.paihuo("wait", label, code=1)


class WaitTest(TasksCase):
    def at_a_terminal(self, *args):
        """Starts it with a terminal; returns (the process, the terminal, hears(words))."""
        ours, theirs = pty.openpty()
        self.addCleanup(os.close, ours)
        proc = subprocess.Popen(
            [sys.executable, self.script] + list(args),
            cwd=self.work,
            env=self.env,
            stdin=theirs,
            stdout=subprocess.PIPE,
            stderr=theirs,
        )
        os.close(theirs)
        self.addCleanup(proc.kill)
        said = [b""]

        def hears(words):
            while words.encode("utf-8") not in said[0]:
                piece = os.read(ours, 4096)
                self.assertTrue(piece, said)
                said[0] += piece
            return said[0].decode("utf-8", "replace")

        return proc, ours, hears

    def test_at_a_terminal(self):
        """There it says how to end the text, and that Ctrl-C does not stop a task."""
        proc, terminal, hears = self.at_a_terminal("run", "cli:gate", "-")
        hears("输入任务内容，最后按 Ctrl-D：")
        os.write(terminal, b"hello\n\x04")
        hears("等它做完。按 Ctrl-C 只是不等了，任务会继续。")
        self.open_gate()
        self.assertEqual(proc.communicate(timeout=30)[0], b"gate open\n")
        os.unlink(self.gate)
        proc, _terminal, hears = self.at_a_terminal("run", "cli:gate", "x", "--no-wait")
        self.assertNotIn("Ctrl-C", hears("等结果：paihuo wait"))
        self.assertTrue(WHOLE.fullmatch(proc.communicate(timeout=30)[0].decode("utf-8").strip()))

    def test_what_was_given(self):
        first, second = self.start("cli:echo", text="a"), self.start("cli:echo", text="b")
        self.assertEqual(self.paihuo("wait", first)[0], "answer to a\n")
        self.assertEqual(self.paihuo("wait", second[:9])[0], "answer to b\n")
        out, _err = self.paihuo("wait", second[:9], first)
        self.assertEqual(
            out.splitlines(),
            ["[完成] cli:echo  %s  answer to %s" % (s[:12], t) for s, t in ((second, "b"), (first, "a"))],
        )
        said = self.json("wait", first)
        self.assertEqual((said["command"], said["sessions"][0]["sid"]), ("wait", first))
        self.assertNotIn("run", said)
        self.assertNotIn("folder", said)

    def test_what_nobody_knows(self):
        out, err = self.paihuo("wait", "cli-ffffffff", code=1)
        self.assertEqual(out, "FAIL sid not found\n")
        self.assertIn("没有这个会话，看有哪些：paihuo sessions", err)
        out, err = self.paihuo("wait", "run-0123456789ab", code=1)
        self.assertEqual(out, "")
        self.assertIn("没有这个会话", err)
        said = self.json("wait", "run-0123456789ab", code=1)
        self.assertEqual((said["code"], said["http_status"]), ("refused", 404))

    def test_a_label_after_a_restart(self):
        label = self.json("run", "cli:say", "cli:fail", "x", code=1)["run"]
        self.mod.BATCH_RUNS.clear()
        out, _err = self.paihuo("wait", label, code=1)
        # In the order in which they began: nobody remembers the other one.
        self.assertEqual(sorted(line[:4] for line in out.splitlines()), ["[失败]", "[完成]"])

    def test_a_label_after_a_restart_that_a_task_did_not_live_to_see(self):
        """What had not begun is nowhere in the answer. That is no "all done"."""
        label = self.json("run", "cli:say", "cli:nope", "x", code=1)["run"]
        self.mod.BATCH_RUNS.clear()
        out, err = self.paihuo("wait", label, code=1)
        self.assertRegex(out, r"^\[完成\] cli:say  cli-[0-9a-f]{8}  x\n$")
        self.assertIn("[失败] 有 1 个任务没有开始过", err)
        said = self.json("wait", label, code=1)
        self.assertEqual((said["code"], len(said["sessions"])), ("task_failed", 1))
        self.assertIn("要重新派", said["hints"][0])
        # A label that the service made has no number.
        said = self.call("POST", "/start", {"tasks": [{"target": "cli:say"}], "text": "x"})[1]
        self.assertEqual(self.paihuo("wait", said["run"])[0], "x\n")

    def test_one_ends_before_the_others(self):
        self.add_cli("second", FIRST + "time.sleep(1.5); print('RESULT: x')")
        proc, said = self.popen("run", "cli:gate", "cli:second", "x")
        self.soon(lambda: "[完成] cli:second\n" in said()[1])
        self.open_gate()
        self.assertEqual(proc.wait(30), 0)
        self.assertEqual(said()[1].count("[完成]"), 1, said())

    def interrupt(self, *args):
        """Ctrl-C while it waits; returns (stdout, stderr)."""
        proc, said = self.popen(*args)
        self.soon(lambda: any(e["target"] == "cli:gate" for _sid, e in self.entries()))
        time.sleep(1.5)  # Now it is in /wait.
        began = time.monotonic()
        proc.send_signal(signal.SIGINT)
        self.assertEqual(proc.wait(20), 130)
        self.assertLess(time.monotonic() - began, 5)
        return said()

    def test_ctrl_c(self):
        out, err = self.interrupt("run", "cli:gate", "x")
        [(sid, _entry)] = self.entries()
        short = sid[:12]
        self.assertEqual(out, "")
        self.assertTrue(
            err.endswith(
                "\n\n不等了，任务还在做。\n接着等：paihuo wait %s\n停下：  paihuo cancel %s\n" % (short, short)
            ),
            err,
        )
        self.assertEqual(self.activity(sid), "processing")
        self.open_gate()
        self.assertEqual(self.paihuo("wait", short)[0], "gate open\n")

    def test_ctrl_c_with_json(self):
        out, err = self.interrupt("run", "cli:gate", "cli:say", "x", "--json")
        said = json.loads(out)
        self.assertEqual(err, "")
        self.assertEqual((said["ok"], said["exit_code"], said["code"]), (False, 130, "cancelled"))
        self.assertIn("paihuo wait " + said["run"], said["hints"][0])
        self.assertEqual(len(said["sessions"]), 2)

    def test_send(self):
        [row] = self.json("run", "acp:first-only", "one")["sessions"]
        sid = row["sid"]
        out, err = self.paihuo("send", sid[:12], "two")
        self.assertEqual(out, "")
        self.assertIn("没有结论行，看全文：paihuo show " + sid[:12], err)
        self.assertEqual(self.paihuo("send", sid, "three", "--no-wait")[0], sid + "\n")
        self.paihuo("wait", sid)
        [row] = self.json("send", sid, "four")["sessions"]
        self.assertEqual((row["sid"], row["status"]), (sid, "ok"))

    def test_send_leaves_the_text_as_it_is(self):
        sid = self.start("acp:echo")
        self.wait(sid)
        self.paihuo("send", sid, "-", stdin="一\n \"two\" ".encode("utf-8"))
        self.assertEqual(self.show(sid)["markdown"], "一\n \"two\" ")
        self.paihuo("send", sid, "cli:codex")  # It looks like a target, and may.
        self.assertEqual(self.show(sid)["markdown"], "cli:codex")

    def test_send_that_is_refused(self):
        sid = self.start("cli:echo")
        self.wait(sid)
        busy, ended = self.start("acp:hang"), self.start("acp:ok")
        self.wait(ended)
        self.paihuo("cancel", ended)
        for name, words in (
            (ended, "会话已经结束，不能接着说，要重新派"),
            (sid, "这个目标不能接着说，要重新派"),
            (busy, "上一轮还没做完，先等：paihuo wait " + busy[:12]),
            ("cli-ffffffff", "没有这个会话"),
        ):
            out, err = self.paihuo("send", name, "x", code=1)
            self.assertEqual(out, "")
            self.assertIn("paihuo 没有照做：", err)
            self.assertIn(words, err)
            self.assertEqual(self.json("send", name, "x", code=1)["code"], "refused")


class ShowTest(TasksCase):
    def ran(self, target):
        sid = self.start(target)
        self.wait(sid)
        return sid

    def log(self, sid):
        with open(os.path.join(self.dir, "logs", sid + ".md"), encoding="utf-8") as fh:
            return fh.read()

    def test_the_whole_text(self):
        self.add_cli("lines", "for n in range(1203): print('' if n % 7 else 'line %d' % n)")
        for target in ("cli:long", "cli:lines", "acp:ok"):
            sid = self.ran(target)
            out, err = self.paihuo("show", sid[:12])
            self.assertEqual((out, err), (self.log(sid), ""), target)
        said = self.json("show", sid)
        self.assertEqual(
            sorted(said),
            ["command", "duration_sec", "exit_code", "files", "ok", "process_exit_code", "sid", "text"],
        )
        self.assertEqual((said["sid"], said["text"], said["files"]), (sid, "RESULT: ok 1", []))

    def test_a_task_that_goes_on(self):
        self.add_cli("grow", FIRST + "for n in range(400): print('line %04d' % n, 'x' * 40)\nsys.stdout.flush()\ntime.sleep(30)")
        sid = self.start("cli:grow")
        # The log begins with the command, a moment after /start has answered.
        self.soon(lambda: os.path.exists(os.path.join(self.dir, "logs", sid + ".md")))
        self.soon(lambda: "line 0399" in self.log(sid))
        out, err = self.paihuo("show", sid)
        self.assertIn("还在做，只显示最近的部分。\n", err)
        lines = out.splitlines()
        self.assertTrue(10 < len(lines) < 400, len(lines))
        self.assertEqual(lines, self.log(sid).splitlines()[-len(lines):])
        self.assertTrue(self.json("show", sid)["truncated"])

    def test_nothing_yet(self):
        sid = self.start("acp:hang")
        words = "没有内容。看结论：paihuo wait %s\n" % sid[:12]
        self.assertEqual(self.paihuo("show", sid), ("", words))

    def test_a_line_that_is_too_long(self):
        self.add_cli("wide", "print('a' * 20000); print('b' * 3500); print('c' * 3500); print('end')")
        sid = self.ran("cli:wide")
        out, err = self.paihuo("show", sid)
        self.assertEqual(
            out.splitlines(), ["a" * 3000, "b" * 3500, "c" * 3500, "end"]
        )
        path = os.path.join(self.dir, "logs", sid + ".md")
        self.assertEqual(err, "[注意] 有的行太长，只有开头：完整日志在 %s\n" % path)
        self.assertTrue(self.json("show", sid)["truncated"])
        self.add_cli("wide2", "print('b' * 3500); print('c' * 3500)")
        self.assertEqual(self.paihuo("show", self.ran("cli:wide2"))[1], "")

    def test_failed_and_unknown(self):
        sid = self.ran("cli:fail")
        words = "没有内容。看结论：paihuo wait %s\n" % sid[:12]
        self.assertEqual(self.paihuo("show", sid), ("", words))
        self.assertIn("没有这个会话", self.paihuo("show", "cli-ffffffff", code=1)[1])

    def test_a_reader_that_leaves(self):
        self.add_cli("big", "for n in range(40000): print('line %06d' % n, 'x' * 40)")
        sid = self.ran("cli:big")
        done = subprocess.run(
            ["bash", "-c", '"$@" | head -1; echo "${PIPESTATUS[0]}"', "x", sys.executable, self.script, "show", sid],
            env=self.env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
        )
        self.assertEqual(done.stdout.decode("utf-8"), "line 000000 %s\n0\n" % ("x" * 40))
        self.assertEqual(done.stderr, b"")


class ListTest(TasksCase):
    def test_targets(self):
        out, err = self.paihuo("targets")
        ids = [row["id"] for row in self.rows("/targets")[1]["targets"]]
        self.assertEqual((out.splitlines(), err), (ids, ""))
        said = self.json("targets")
        self.assertEqual([row["id"] for row in said["targets"]], ids)
        self.assertEqual((said["targets"][0]["tier"], said["island"]), ("standard", "missing"))

    def test_an_island_that_is_closed_is_named(self):
        self.fake_island("sys.exit('no app')\n")
        self.assertIn("[注意] Vibe Island 响应异常，不影响其他目标。\n", self.paihuo("targets")[1])
        self.mod.running_programs = lambda: "/sbin/launchd\n"
        for command in ("targets", "sessions"):
            self.assertIn("[注意] Vibe Island 没有打开", self.paihuo(command)[1])
        said = self.json("run", "auto-claude", "x", code=2)
        self.assertIn("Vibe Island 没有打开", said["hints"][-1])

    def test_no_targets(self):
        for kind in ("acp", "cli"):
            with open(os.path.join(self.dir, kind + "-targets.json"), "w") as fh:
                fh.write("[]")
        with mock.patch.dict(os.environ, PAIHUO_EXPERIMENTAL="0"):
            said = self.paihuo("targets")
        self.assertEqual(said, ("", "一个目标都没有，看缺什么：paihuo scan\n"))

    def test_sessions(self):
        done, failed = self.start("cli:echo", text="x"), self.start("cli:fail")
        for sid in (done, failed):
            self.wait(sid)
        busy = self.start("cli:gate", text="a long\nprompt")
        out, err = self.paihuo("sessions")
        self.assertEqual(err, "")
        when = r"\d\d-\d\d \d\d:\d\d"
        for line, pattern in zip(
            out.splitlines(),
            (
                r"\[在做\] %s  %s  cli:gate  a long prompt" % (when, busy[:12]),
                r"\[失败\] %s  %s  cli:fail  FAIL exit 4: .*" % (when, failed[:12]),
                r"\[完成\] %s  %s  cli:echo  answer to x" % (when, done[:12]),
            ),
        ):
            self.assertRegex(line, "^" + pattern + "$")
        out, err = self.paihuo("sessions", "-n", "2")
        self.assertEqual((out.count("\n"), err), (2, "还有 1 个，用 -n 看更多。\n"))
        said = self.json("sessions", "-n", "1")
        self.assertEqual((said["total"], [row["sid"] for row in said["sessions"]]), (3, [busy]))

    def test_the_time_is_that_of_this_computer(self):
        row = {"createdAt": "2026-01-02T23:30:00Z"}
        with mock.patch.dict(os.environ, TZ="UTC-8"):
            time.tzset()
            self.assertEqual(paihuo_tasks.began_at(row), "01-03 07:30")
        time.tzset()
        for strange in (None, "", "2026-01-02 23:30", 1767396600):
            self.assertEqual(paihuo_tasks.began_at({"createdAt": strange}), "")


class CancelTest(TasksCase):
    def test_several(self):
        first, second = self.start("cli:gate"), self.start("cli:gate")
        out, err = self.paihuo("cancel", first[:12], "cli-ffffffff", second, first[:12], code=1)
        self.assertEqual(out, "[停下] %s\n[停下] %s\n" % (first[:12], second[:12]))
        self.assertEqual(err, "[失败] cli-ffffffff：没有这个会话，看有哪些：paihuo sessions\n")
        for sid in (first, second):
            self.assertNotEqual(self.activity(sid), "processing")
        self.assertEqual(self.paihuo("cancel", first)[0], "[停下] %s\n" % first[:12])
        said = self.json("cancel", first, "cli-ffffffff", code=1)
        self.assertEqual(said["sessions"][0], {"sid": first, "stopped": True})
        self.assertEqual(
            said["sessions"][1],
            {"sid": "cli-ffffffff", "stopped": False, "error": "sid not found"},
        )

    def test_a_conversation_that_stays(self):
        self.add_cli("talk", SAY, session="uuid", resume=["{session}"])
        with mock.patch.object(self.mod, "exec_stop", lambda _body, _hop: (200, {"exit_code": 0, "note": "x"})):
            out, _err = self.paihuo("cancel", "cli-12345678")
        self.assertEqual(out, "[停下] cli-12345678  对话还在，可以用 send 接着说\n")

    def test_a_label_with_tasks_in_line(self):
        label = self.paihuo("run", *(["cli:gate"] * 6 + ["x", "--no-wait"]))[0].strip()
        self.soon(lambda: len(self.entries()) == 4)
        out, _err = self.paihuo("cancel", label)
        self.assertEqual(out.count("[停下]"), 6, out)
        out, _err = self.paihuo("wait", label, code=1)
        self.assertEqual(out.count("FAIL stopped"), 6, out)
        self.assertEqual(self.paihuo("cancel", label), ("", "没有还在做的任务。\n"))
        self.assertEqual(self.json("cancel", label)["sessions"], [])

    def test_what_vibe_island_refuses(self):
        """That is HTTP 200, with an `exit_code`."""
        self.mod.ISLAND = os.path.join(self.dir, ".vibe-island", "bin", "island")
        words = "[失败] zzz：没有这个目标或会话：paihuo targets，paihuo sessions\n"
        self.assertEqual(self.paihuo("cancel", "zzz", code=1), ("", words))
        self.fake_island("sys.exit('no session zzz')\n")
        out, err = self.paihuo("cancel", "zzz", code=1)
        self.assertEqual((out, err), ("", "[失败] zzz：no session zzz\n"))
        said = self.json("cancel", "zzz", code=1)
        self.assertEqual((said["code"], said["sessions"][0]["stopped"]), ("not_stopped", False))

    def test_without_a_word_the_service_goes_on(self):
        self.paihuo("cancel", code=2)
        self.assertEqual(self.call("GET", "/health")[0], 200)


class RemoteTaskTest(TasksCase, RemoteCase):
    def test_a_question_is_not_the_end(self):
        stub = self.agent()
        asks = a_task("input-required", note="Which branch?")
        stub.script("SendMessage", asks, a_task("completed", "RESULT: merged"), asks)
        out, err = self.paihuo("run", "a2a:far", "merge it", code=1)
        [(sid, _entry)] = self.entries()
        short = sid[:12]
        self.assertEqual(out, "")
        words = "它在问你。看问题：paihuo show %s；回答：paihuo send %s \"…\"\n" % (short, short)
        self.assertIn("[等你] " + words, err)
        self.assertNotIn("目录：", err)  # It gets no folder.
        self.assertIn("Which branch?", self.paihuo("show", short)[0])
        self.assertEqual(self.paihuo("send", short, "main")[0], "merged\n")
        said = self.json("run", "a2a:far", "x", "--folder", ".", code=1)
        self.assertEqual((said["code"], said["message"]), ("needs_input", "对方在等你回答。"))
        self.assertEqual(said["sessions"][0]["attention"], "input-required")
        self.assertTrue(any("paihuo send" in hint for hint in said["hints"]), said)
        out, _err = self.paihuo("run", "a2a:far", "cli:say", "x", code=1)
        self.assertRegex(out, r"^\[等你\] a2a:far  a2a-[0-9a-f]{8}  它在问你。")
        self.assertRegex(self.paihuo("sessions", "-n", "2")[0], r"(?m)^\[等你\] .*a2a:far")


class PluginTaskTest(TasksCase, PluginCase):
    def test_our_default_folder_is_not_reported_as_unused(self):
        self.add()
        _out, err = self.paihuo("run", "echo:plain", "x")
        self.assertNotIn("用不上", err)
        self.assertNotIn("目录：", err)
        label = self.paihuo("run", "echo:plain", "echo:plain", "x", "--no-wait")[0]
        self.assertEqual(self.paihuo("wait", label.strip())[1], "")
        _out, err = self.paihuo("run", "echo:plain", "x", "--folder", ".", "--model", "big")
        self.assertRegex(err, r"\[注意\] echo:plain 用不上：(--folder、--model|--model、--folder)\n")

    def test_among_other_targets(self):
        self.add()
        out, _err = self.paihuo("run", "echo:plain", "cli:say", "x")
        self.assertEqual(out.count("[完成]"), 2, out)
        # The plugin is known, so the service says what is wrong.
        out, _err = self.paihuo("run", "echo:nope", "cli:say", "x", code=1)
        self.assertIn("[失败] echo:nope  FAIL unknown echo target", out)

    def test_files_that_were_handed_back(self):
        self.add()
        sid = self.start("echo:plain")
        self.wait(sid)
        self.mod.update_registry_session(sid, {"files": ["/a/b.png"]})
        for command in ("wait", "show"):
            self.assertEqual(self.paihuo(command, sid)[1], "[文件] /a/b.png\n")
        self.assertEqual(self.json("wait", sid)["sessions"][0]["files"], ["/a/b.png"])
        self.assertEqual(self.json("show", sid)["files"], ["/a/b.png"])


class IslandTaskTest(TasksCase):
    SID = "9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d"

    def test_a_question_of_island_is_named_while_it_waits(self):
        state = os.path.join(self.dir, "island.json")
        row = {"sid": self.SID, "agent": "claude", "activity": "processing", "attention": "permission"}

        def island(**fields):
            with open(state + ".new", "w") as fh:
                json.dump({"sessions": [dict(row, **fields)]}, fh)
            os.replace(state + ".new", state)

        island()
        self.fake_island(
            "import os\n"
            "if args[:2] == ['start', '--list']: print(json.dumps({'targets': [{'id': 'auto-claude'}]}))\n"
            "elif args[0] == 'start': print(json.dumps({'sid': %r, 'args': args}))\n"
            "elif args[0] == 'show': print(json.dumps({'items': [{'text': 'RESULT: painted'}]}))\n"
            "else: print(open(%r).read())\n" % (self.SID, state)
        )
        proc, said = self.popen("run", "auto-claude", "x")
        words = "[注意] auto-claude：在 Vibe Island 里等你处理（permission）\n"
        self.soon(lambda: words in said()[1])
        time.sleep(3)
        self.assertIsNone(proc.poll())
        island(activity="waiting_for_input", attention="question")
        self.assertEqual(proc.wait(30), 0)
        out, err = said()
        self.assertEqual((out, err.count(words)), ("painted\n", 1))
        self.assertIn("[派出] auto-claude  %s\n" % self.SID, err)


class NodeTaskTest(Command, NodeCase):
    def setUp(self):
        super().setUp()
        app = os.path.join(self.mac.home, "code")
        os.makedirs(app, exist_ok=True)
        self.set_up_command(self.mac.dir, self.mac.port, self.mac.key, self.mac.home, app)

    def test_the_folder_is_one_of_that_machine(self):
        out, err = self.paihuo("run", "tokyo/cli:cwd", "x")
        self.assertEqual(out.strip(), os.path.join(self.tokyo.dir, "workspace"))
        self.assertIn(
            "目录：tokyo/cli:cwd 在那台机器的 workspace 里做，要指定就加 --folder\n", err
        )
        there = os.path.join(self.tokyo.home, "far")
        os.makedirs(there, exist_ok=True)
        out, err = self.paihuo("run", "tokyo/cli:cwd", "x", "--folder", "~/far")
        self.assertEqual(out.strip(), there)
        self.assertIn("目录：~/far\n", err)
        out, err = self.paihuo("run", "tokyo/cli:cwd", "cli:cwd", "x")
        self.assertIn(os.path.join(self.tokyo.dir, "workspace"), out)
        self.assertIn(self.cwd, out)
        self.assertEqual(err.count("目录："), 2)
        # The machine is known, so the service says what is wrong.
        out, _err = self.paihuo("run", "tokyo/nope:x", "cli:cwd", "x", code=1)
        self.assertIn("[失败] tokyo/nope:x", out)
        self.assertIn("[完成] cli:cwd", out)

    def test_the_other_commands(self):
        path, open_gate = self.gate()
        sid = self.start("tokyo/cli:gate", path)
        short = sid[: len("tokyo/cli-12345678")]
        self.assertRegex(short, r"^tokyo/cli-[0-9a-f]{8}$")
        _out, err = self.paihuo("wait", short, "--timeout", "1", code=4)
        self.assertIn("paihuo wait " + short, err)
        self.assertNotIn("[注意]", err)
        self.assertEqual(self.paihuo("cancel", short)[0], "[停下] %s\n" % short)
        sid = self.start("tokyo/acp:long")
        self.wait(sid)
        short = sid[: len("tokyo/acp-12345678")]
        self.assertEqual(self.paihuo("wait", short)[0], "long ok\n")
        self.assertEqual(self.paihuo("show", short)[0], self.tokyo.read("logs", sid[6:] + ".md"))
        self.assertIn(short, self.paihuo("sessions")[0])
        open_gate()
        out, err = self.paihuo("wait", "tokyo/cli-00000000", code=1)
        self.assertEqual(out, "FAIL sid not found\n")
        self.assertIn("没有这个会话，看有哪些：paihuo sessions", err)
        [row] = self.json("wait", "tokyo/cli-00000000", code=1)["sessions"]
        self.assertEqual((row["error"], row["result"]), ("sid not found", "FAIL sid not found"))

    def test_a_machine_that_does_not_answer_has_not_failed(self):
        stub = self.box()
        sid = self.start("box/cli:stub")
        stub.shut()
        self.addCleanup(stub.open)  # close() expects it.
        out, err = self.paihuo("wait", sid, "--timeout", "2", code=4)
        self.assertEqual(out, "")
        self.assertIn("[注意] box/cli:stub：node unreachable，还在试\n", err)
        self.assertIn("[注意] box：node unreachable", self.paihuo("targets")[1])
        out, err = self.paihuo("run", "box/cli:stub", "x", code=1)
        self.assertEqual(out, "FAIL node unreachable\n")
        self.assertIn("[失败] box/cli:stub：那台机器连不上，任务没有发出\n", err)
        _out, err = self.paihuo("cancel", sid, code=1)
        self.assertIn("任务可能还在做：先看 paihuo wait %s，不要重新派\n" % sid, err)


class StepsTest(unittest.TestCase):
    """How long it asks each time, with a clock of its own."""

    def waited(self, limit, ends_after=float("inf")):
        now, asked, said = [0.0], [], []

        class Service(object):
            def need(self, _method, path, limit):
                seconds = int(re.search(r"timeout=(\d+)", path).group(1))
                asked.append(seconds)
                now[0] += seconds + 0.01
                activity = "done" if now[0] >= ends_after else "processing"
                row = {"sid": "x", "target": "cli:x", "activity": activity}
                return {"sessions": [dict(row, status="ok", duration_sec=now[0])], "counts": {}}

        with mock.patch.object(paihuo_tasks.time, "monotonic", lambda: now[0]):
            with mock.patch.object(paihuo_tasks.cli, "err_say", said.append):
                watch = paihuo_tasks.Watch("wait", Service(), {"sids": "x"}, limit)
                return watch.until_over(), asked, said

    def test_without_a_limit(self):
        done, asked, said = self.waited(None, ends_after=200)
        self.assertEqual((done, asked), (True, [1, 2, 4, 8, 16, 32, 60, 60, 60]))
        self.assertEqual(said, ["还在做：cli:x（63 秒）", "还在做：cli:x（123 秒）", "还在做：cli:x（183 秒）"])

    def test_with_a_limit(self):
        self.assertEqual(self.waited(5), (False, [1, 2, 2], []))
        self.assertEqual(self.waited(1), (False, [1], []))
        self.assertEqual(self.waited(100)[1], [1, 2, 4, 8, 16, 32, 37])

    def test_what_it_says_when_something_changes(self):
        def row(number, status, **fields):
            activity = {"ok": "done", "running": "processing", "queued": "queued"}[status]
            sid = None if status == "queued" else "cli-%d2345678-1-1-1-1" % number
            named = {"sid": sid, "target": "cli:%d" % number, "activity": activity}
            return dict(named, status=status, **fields)

        said = []
        watch = paihuo_tasks.Watch("run", None, {"run": "x"}, options=["model"])
        with mock.patch.object(paihuo_tasks.cli, "err_say", said.append):
            for rows, words in (
                (
                    [row(1, "ok", ignored=["folder", "model"]), row(2, "running"), row(3, "queued")],
                    ["[派出] cli:1  cli-12345678", "[注意] cli:1 用不上：--model"]
                    + ["[派出] cli:2  cli-22345678", "[排队] cli:3"],
                ),
                ([row(1, "ok"), row(2, "running"), row(3, "queued")], []),
                (
                    [row(1, "ok"), row(2, "ok"), row(3, "running", error="node unreachable")],
                    ["[完成] cli:2", "[派出] cli:3  cli-32345678"]
                    + ["[注意] cli:3：node unreachable，还在试"],
                ),
                ([row(1, "ok"), row(2, "ok"), row(3, "running")], []),
                ([row(1, "ok"), row(2, "ok"), row(3, "ok")], []),  # The conclusions follow.
            ):
                del said[:]
                watch.take(rows)
                self.assertEqual(said, words)

    def test_a_row_is_over_only_with_its_status(self):
        """The service writes `status` a moment after `activity`."""
        over = paihuo_tasks.over
        self.assertFalse(over({"activity": "done", "status": "running"}))
        self.assertTrue(over({"activity": "done", "status": "ok"}))
        self.assertTrue(over({"activity": "done"}))
        self.assertFalse(over({"activity": None, "status": "failed", "error": "x"}))


if __name__ == "__main__":
    unittest.main()
