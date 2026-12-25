"""What of a task reaches the reader: closed streams, other encodings, long conclusions."""

import json
import os
import subprocess
import sys
import unittest

import paihuo_tasks
from tests.test_cli_tasks import SHORT, TasksCase


class StreamTest(TasksCase):
    """The work is done by then: how the caller set up its streams must not cost it."""

    def shell(self, redirect, *args, **env):
        """The command as a shell starts it, for example with `2>&-`; returns bytes."""
        done = subprocess.run(
            ["bash", "-c", '"$@" ' + redirect, "x", sys.executable, self.script] + list(args),
            cwd=self.work,
            env=dict(self.env, **env),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
        )
        self.assertEqual(done.returncode, 0, done)
        return done.stdout, done.stderr

    def test_standard_error_is_closed(self):
        run = ("run", "cli:say", "hello")
        self.assertEqual(self.shell("2>&-", *run), (b"hello\n", b""))
        said = json.loads(self.shell("2>&-", *(run + ("--json",)))[0].decode("utf-8"))
        self.assertEqual(said["sessions"][0]["result"], "hello")

    def test_nobody_reads_standard_error(self):
        """That is no reason to end: the conclusion goes to standard output."""
        run = ("run", "cli:say", "hello")
        self.assertEqual(self.shell("2> >(true)", *run), (b"hello\n", b""))
        self.assertEqual(len(self.entries()), 1)
        self.shell("2> >(true); test $? = 1", "wait", "cli-ffffffff")

    def test_standard_output_is_closed(self):
        err = self.shell(">&-", "run", "cli:say", "x", "--no-wait")[1].decode("utf-8")
        self.assertIn("[派出] cli:say  " + self.entries()[0][0][:12], err)
        self.assertEqual(self.shell(">&-", "run", "cli:say", "x", "--json"), (b"", b""))

    def test_an_encoding_that_knows_fewer_characters(self):
        run = ("run", "cli:say", "caf\u00e9 通过 \u2705")
        for encoding, line in (
            ("gbk", "caf\u00e9 通过 \\u2705\n".encode("gbk")),
            ("latin-1", b"caf\xe9 \\u901a\\u8fc7 \\u2705\n"),
            ("ascii", b"caf\\xe9 \\u901a\\u8fc7 \\u2705\n"),
        ):
            self.assertEqual(self.shell("", *run, PYTHONIOENCODING=encoding)[0], line)
            out, err = self.shell("", *(run + ("--json",)), PYTHONIOENCODING=encoding)
            # Whoever reads JSON expects UTF-8.
            self.assertEqual(json.loads(out.decode("ascii"))["sessions"][0]["result"], run[2])
            self.assertEqual((out.count(b"\n"), err), (1, b""))
        out = self.shell("", *(run + ("--json",)), PYTHONIOENCODING="utf8")[0]
        self.assertIn(run[2], out.decode("utf-8"))


class LongTest(TasksCase):
    END = "and the most important word is NOT-DONE"

    def test_a_long_conclusion_among_others(self):
        text = "x" * 320 + " " + self.END
        said = self.json("run", "cli:say", "cli:say", text)
        self.assertEqual([row["result"] for row in said["sessions"]], [text, text])
        self.assertEqual(self.json("wait", said["run"])["sessions"], said["sessions"])
        out, _err = self.paihuo("run", "cli:say", "cli:say", text)
        for line in out.splitlines():
            sid = SHORT.search(line).group()
            end = "  %s…（完整结论：paihuo wait %s）" % ("x" * 300, sid)
            self.assertTrue(line.endswith(end), line)
            self.assertEqual(self.paihuo("wait", sid)[0], text + "\n")
        self.assertNotIn("…", self.paihuo("run", "cli:say", "cli:say", "x" * 299)[0])
        self.assertEqual(paihuo_tasks.LINE_MAX, self.mod.FANOUT_RESULT_MAX)

    def test_a_long_reason(self):
        """The service cuts the line of a failed task too, and has all of it in `error`."""
        long = "a reason " * 50 + "at the end"
        row = {"target": "cli:x", "activity": "failed", "status": "failed", "error": long}
        row["result"] = ("FAIL " + long)[:300]
        self.assertEqual(paihuo_tasks.conclusion(row), "FAIL " + long)
        self.assertTrue(paihuo_tasks.line_of(row).endswith("…"))


class ReasonTest(TasksCase):
    def test_an_agent_that_uses_the_words_of_an_error(self):
        """What it writes to stderr is the reason, and no message of the service."""
        path = os.path.join(self.dir, "acp-targets.json")
        with open(path, encoding="utf-8") as fh:
            entries = json.load(fh)
        reason = "Error: acp session expired, or the folder must be trusted first."
        code = "import sys; sys.exit(%r)" % reason
        entries.append({"name": "expired", "cmd": sys.executable, "args": ["-c", code]})
        with open(path, "w", encoding="utf-8") as fh:
            json.dump([dict({"permission": "work"}, **entry) for entry in entries], fh)
        out, err = self.paihuo("run", "acp:expired", "x", code=1)
        self.assertEqual(out, "FAIL acp start failed\n")
        self.assertIn("\n[失败] acp:expired：", err)
        self.assertTrue(err.endswith("\n%s\n" % reason), err)
        self.assertNotIn("重新派", err)
        self.assertEqual(self.json("run", "acp:expired", "x", code=1)["hints"], [])
        explained = paihuo_tasks.explained
        self.assertEqual(explained("cli-1", "acp error -32000: session expired, log in"), "")
        for kind in ("acp", "cli", "a2a", "gemini", "grokbot"):
            self.assertIn("要重新派", explained("cli-1", kind + " session expired"))


class WindowTest(TasksCase):
    """grokbot:desktop, with a stand-in for its window."""

    def setUp(self):
        super().setUp()
        self.mod.grokbot_desktop.APP_PATH = self.dir  # Something that exists.
        self.turn = {"status": "done", "bot": "B", "bot_id": "1", "text": "x", "result": "fine"}
        self.mod.grokbot_desktop.run_turn = lambda *_args, **_options: self.turn

    def test_a_conclusion_of_a_task_that_failed(self):
        """It has no FAIL in it, so the command has to say it."""
        self.turn.update(status="timeout", result="partial answer")
        words = "[失败] grokbot:desktop：没有做完，上面是它最后的结论\n"
        out, err = self.paihuo("run", "grokbot:desktop", "x", code=1)
        self.assertEqual(out, "partial answer\n")
        self.assertIn(words, err)
        self.turn.update(result="FAIL no answer")
        out, err = self.paihuo("run", "grokbot:desktop", "x", code=1)
        self.assertEqual(out, "FAIL no answer\n")
        self.assertNotIn("[失败]", err)

    def test_a_module_that_is_not_there_any_more(self):
        """paihuo runs, so nobody has to start it."""
        [row] = self.json("run", "grokbot:desktop", "x")["sessions"]
        self.mod.grokbot_desktop = None
        out, err = self.paihuo("send", row["sid"], "again", code=1)
        self.assertEqual(out, "")
        self.assertIn("paihuo 没有照做：grokbot bridge unavailable", err)
        self.assertIn("原因见 paihuo scan", err)
        self.assertNotIn("停止", err)
        said = self.json("send", row["sid"], "again", code=1)
        self.assertEqual((said["code"], said["http_status"]), ("refused", 503))
        self.assertEqual(self.paihuo("wait", row["sid"])[0], "fine\n")

    def test_a_session_that_was_archived(self):
        [row] = self.json("run", "grokbot:desktop", "x")["sessions"]
        self.assertEqual(self.call("POST", "/archive", {"sid": row["sid"]})[0], 200)
        err = self.paihuo("send", row["sid"], "again", code=1)[1]
        self.assertIn("会话已经结束，不能接着说，要重新派", err)

    def test_why_a_target_is_missing_in_the_list(self):
        self.mod.grokbot_desktop = None
        self.mod.EXPERIMENTAL_LOAD_ERRORS["grokbot"] = "load failed: broken import"
        out, err = self.paihuo("targets")
        self.assertNotIn("grokbot", out)
        self.assertIn("[注意] grokbot：load failed: broken import\n", err)
        said = self.json("targets")
        self.assertEqual(said["experimental"]["grokbot"], "load failed: broken import")


if __name__ == "__main__":
    unittest.main()
