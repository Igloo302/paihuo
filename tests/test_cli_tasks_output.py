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


class SessionTest(TasksCase):
    def test_a_conclusion_of_a_task_that_failed(self):
        """An older paihuo on another machine may give one without FAIL in it."""
        row = {"sid": "box/gemini-1", "activity": "failed", "result": "partial answer"}
        self.assertEqual(paihuo_tasks.reason_of(row), "没有做完，上面是它最后的结论")
        self.assertEqual(paihuo_tasks.reason_of(dict(row, result="FAIL no answer")), "")

    def test_a_session_that_was_archived(self):
        [row] = self.json("run", "acp:ok", "x")["sessions"]
        self.assertEqual(self.call("POST", "/archive", {"sid": row["sid"]})[0], 200)
        err = self.paihuo("send", row["sid"], "again", code=1)[1]
        self.assertIn("会话已经结束，不能接着说，要重新派", err)

    def test_a_session_from_before_its_target_became_a_plugin(self):
        sid = "gemini-12345678-1234-1234-1234-123456789012"
        entry = {"kind": "gemini", "activity": "done", "result": "fine", "at": "2026-12-20T00:00:00Z"}
        self.mod.record_dispatch(sid, "gemini:web", "", dict(entry, expired=True, settled=True))
        with self.mod.open_private(self.mod.acp_log_path(sid), os.O_TRUNC) as fh:
            fh.write("RESULT: fine\n")
        self.assertEqual(self.paihuo("wait", "gemini-1234")[0], "fine\n")
        said = self.json("send", sid, "again", code=1)
        self.assertEqual((said["code"], said["http_status"]), ("refused", 410))
        self.assertIn("Start a new one", said["message"])


if __name__ == "__main__":
    unittest.main()
