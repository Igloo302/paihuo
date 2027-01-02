"""How the commands for tasks find the service, and what they say if it is not there."""

import calendar
import contextlib
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import paihuo_cli
import paihuo_tasks
from tests.harness import ROOT, free_port
from tests.test_cli_tasks import TasksCase

ALL = (
    ("targets",),
    ("run", "cli:say", "x"),
    ("wait", "cli-12345678"),
    ("show", "cli-12345678"),
    ("send", "cli-12345678", "x"),
    ("sessions",),
    ("cancel", "cli-12345678"),
    ("events", "--once"),
)


class Program(object):
    """A program on a port. It answers from a script, and notes who sent a key.

    script[path] is a list of (status, payload); each is used once, the last one
    repeats. A payload of bytes breaks off in the middle.
    """

    def __init__(self, server="paihuo/0.1.0", unauthorized=401, **script):
        self.script = {"/" + path: list(answers) for path, answers in script.items()}
        self.seen, self.keys = [], []
        program = self

        class Handler(BaseHTTPRequestHandler):
            server_version, sys_version = server, ""

            def log_message(self, *_args):
                pass

            def answer(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                path = self.path.split("?")[0]
                program.seen.append(path)
                key = self.headers.get("Authorization")
                if key:
                    program.keys.append(key)
                status, payload = unauthorized, {"error": "unauthorized"}
                if key or unauthorized == 200:
                    left = program.script.get(path) or [(404, {"error": "not found"})]
                    status, payload = left.pop(0) if len(left) > 1 else left[0]
                if callable(payload):
                    payload = payload()
                whole = isinstance(payload, bytes)
                body = payload if whole else json.dumps(payload).encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Length", str(len(body) + 100 * whole))
                self.end_headers()
                self.wfile.write(body)

            do_GET = do_POST = answer

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, args=(0.01,), daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class ServiceCase(TasksCase):
    def program(self, *args, **options):
        program = Program(*args, **options)
        self.addCleanup(program.close)
        self.env["PAIHUO_PORT"] = str(program.port)
        return program

    def out_of_reach(self, code, words, hint, *args):
        """The command ends with 3, and says why in both forms."""
        args = args or ("sessions",)
        out, err = self.paihuo(*args, code=3)
        self.assertEqual(out, "")
        self.assertIn("[失败] " + words, err)
        self.assertIn(hint, err)
        said = self.json(*args, code=3)
        self.assertEqual((said["code"], said["command"]), (code, args[0]))
        self.assertIn(words, said["message"])
        self.assertTrue(any(hint in text for text in said["hints"]), said)
        return said


class FindTest(ServiceCase):
    def test_a_service_that_is_not_there(self):
        nobody = free_port()
        self.env["PAIHUO_PORT"] = str(nobody)
        # The lock is held, so it runs, but somewhere else.
        words = "paihuo 在运行，但端口 %d 连不上。" % nobody
        for args in ALL:
            self.out_of_reach("not_running", words, "PAIHUO_PORT", *args)
        # So it is too when the service begins or ends.
        self.out_of_reach("not_running", words, "正在启动或停止，过几秒再试")
        os.unlink(os.path.join(self.dir, "paihuo.lock"))
        words = "paihuo 没有在运行（目录 %s）。" % self.dir
        self.out_of_reach("not_running", words, "paihuo start")

    def test_the_port_that_the_installer_wrote_down(self):
        del self.env["PAIHUO_PORT"]
        with open(os.path.join(self.dir, "service.json"), "w") as fh:
            json.dump({"port": self.port}, fh)
        self.assertEqual(self.paihuo("run", "cli:say", "x")[0], "x\n")
        self.env["PAIHUO_PORT"] = "x"
        self.assertEqual(self.json("sessions", code=2)["code"], "invalid_port")

    def test_a_wrong_port(self):
        """These commands have no --port, so nobody may be told to use it."""
        for port in ("70000", "x"):
            self.env["PAIHUO_PORT"] = port
            for args in ALL:
                said = self.json(*args, code=2)
                self.assertIn("端口号", said["message"])
                self.assertIn("PAIHUO_PORT", said["hints"][0])
                self.assertNotIn("--port", json.dumps(said))

    def test_no_key(self):
        path = os.path.join(self.dir, "api-key.txt")
        os.unlink(path)
        self.out_of_reach("key_missing", "找不到密钥文件", "paihuo init")
        with open(path, "w") as fh:
            fh.write("\n")
        self.out_of_reach("key_empty", "密钥文件是空的", "paihuo init")
        with open(path, "wb") as fh:
            fh.write(b"\xff\xfe\x00bad")
        said = self.out_of_reach("key_invalid", "密钥文件不是 UTF-8 文本", "paihuo init")
        self.assertNotIn("0xff", json.dumps(said))

    def test_a_key_that_does_not_fit(self):
        # Python would put the second one into its error message.
        for key in ("wrong-key", "wrong\nkey", "错的密钥"):
            with open(os.path.join(self.dir, "api-key.txt"), "w", encoding="utf-8") as fh:
                fh.write(key)
            self.secret = key
            self.out_of_reach("auth_mismatch", "密钥对不上", "paihuo restart")

    def test_another_program_does_not_get_the_key(self):
        for options in ({"server": "nginx"}, {"unauthorized": 200}, {"unauthorized": 404}):
            program = self.program(**options)
            words = "端口 %d 上是别的程序，不是 paihuo。" % program.port
            self.out_of_reach("port_in_use", words, "paihuo status", "run", "cli:say", "x")
            self.assertEqual((program.keys, set(program.seen)), ([], {"/mcp"}))

    def test_a_program_that_does_not_speak_http(self):
        listener = Listener(b"220 mail ready\r\n")
        self.addCleanup(listener.close)
        self.env["PAIHUO_PORT"] = str(listener.port)
        self.out_of_reach("port_in_use", "端口 %d 上是别的程序" % listener.port, "paihuo status")
        self.assertNotIn(self.secret, "".join(listener.heard()))

    def test_a_proxy_is_not_asked(self):
        listener = Listener(b"")
        self.addCleanup(listener.close)
        url = "http://127.0.0.1:%d" % listener.port
        names = ("http_proxy", "https_proxy", "all_proxy")
        proxies = {n: url for name in names for n in (name, name.upper())}
        self.assertEqual(self.paihuo("run", "cli:say", "x", no_proxy="", **proxies)[0], "x\n")
        self.assertEqual(listener.heard(), [])


class Listener(object):
    """Takes connections, sends one text and notes what it hears."""

    def __init__(self, greeting):
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.greeting, self.parts = greeting, []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                conn, _address = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.sendall(self.greeting)
                conn.settimeout(1)
                with contextlib.suppress(OSError):
                    self.parts.append(conn.recv(65536))

    def heard(self):
        """What each connection sent."""
        return [part.decode("latin-1") for part in self.parts]

    def close(self):
        self.sock.close()


def called(*args, **env):
    """main() in this process, so that its constants can be changed."""
    out, err = io.StringIO(), io.StringIO()
    with mock.patch.dict(os.environ, env):
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = paihuo_cli.main(list(args))
    return code, out.getvalue(), err.getvalue()


def running(**fields):
    row = {"id": "t1", "sid": "cli-12345678-1234-1234-1234-123456789012", "target": "cli:say"}
    row.update(activity="processing", status="running", result="", duration_sec=1.0)
    return {"sessions": [dict(row, **fields)], "counts": {}, "timed_out": True}


class AnswerTest(ServiceCase):
    def test_an_old_service(self):
        """The version before the batches, as it answered."""
        legacy = {"run": "run-0123456789ab", "sessions": [{"sid": "cli-1", "activity": "done"}]}
        old = "正在运行的 paihuo 是旧版本"
        for command, path, answer in (
            (("run", "cli:say", "x"), "start", (400, {"error": "target required"})),
            (("wait", "cli-12345678"), "wait", (400, {"error": "sid or run required"})),
            (("wait", "run-0123456789ab"), "wait", (200, legacy)),
        ):
            self.program(**{path: [answer]})
            said = self.out_of_reach("service_outdated", old, "paihuo restart", *command)
            self.assertEqual(len(said["hints"]), 1)  # There is nothing to come back to.

    def test_an_old_service_that_has_taken_the_message(self):
        """/send is as old as the service. Nobody may send the message again."""
        sid = running()["sessions"][0]["sid"]
        self.program(send=[(200, {"sid": sid})], wait=[(400, {"error": "sid or run required"})])
        words = "消息已经发出，但正在运行的 paihuo 是旧版本，不能在这里等结论。"
        said = self.out_of_reach("service_outdated", words, "paihuo show cli-12345678", "send", sid, "x")
        self.assertIn("做完之后", said["hints"][1])
        self.assertEqual(said["sessions"], [{"sid": sid}])

    def test_the_newest_session_comes_first(self):
        """The service puts those of other machines behind all of its own."""
        def row(sid, at):
            return {"sid": sid, "createdAt": at, "activity": "done", "agent": "x"}

        # Vibe Island has times of its own.
        rows = [row("isl-4", "2026-12-24T10:00:04.250Z"), row("cli-3", "2026-12-24T10:00:03Z")]
        rows += [row("isl-2", calendar.timegm((2026, 12, 24, 10, 0, 2)) * 1000)]
        rows += [row("cli-1", "2026-12-24T10:00:01Z"), row("odd", None)]
        rows += [row("tokyo/cli-5", "2026-12-24T10:00:05Z"), row("tokyo/cli-0", "2026-12-24T09:00:00Z")]
        self.program(sessions=[(200, {"stdout": json.dumps({"sessions": rows})})])
        said = self.json("sessions")
        names = ["tokyo/cli-5", "isl-4", "cli-3", "isl-2", "cli-1", "tokyo/cli-0", "odd"]
        self.assertEqual([row["sid"] for row in said["sessions"]], names)
        self.assertRegex(self.paihuo("sessions", "-n", "1")[0], r"^\[完成\] \S+ \S+  tokyo/cli-5  x\n$")

    def test_a_service_that_stops(self):
        self.program(sessions=[(503, {"error": "paihuo is stopping"})])
        self.out_of_reach("not_running", "paihuo 正在停止。", "过几秒再试")
        self.program(send=[(503, {"error": "paihuo is stopping", "node": "tokyo"})])
        self.assertEqual(self.json("send", "tokyo/cli-1", "x", code=1)["code"], "refused")
        self.program(send=[(503, {"error": "gemini bridge unavailable"})])
        self.assertEqual(self.json("send", "gemini-1", "x", code=1)["http_status"], 503)

    def test_an_answer_that_nobody_understands(self):
        self.program(sessions=[(200, ["x"])])
        self.assertEqual(self.json("sessions", code=3)["code"], "invalid_answer")

    def test_what_the_service_refuses(self):
        self.program(send=[(410, {"error": "strange", "stderr": "a reason"})])
        _out, err = self.paihuo("send", "cli-12345678", "x", code=1)
        self.assertIn("paihuo 没有照做：strange", err)
        self.assertIn("a reason", err)
        said = self.json("send", "cli-12345678", "x", code=1)
        self.assertEqual((said["code"], said["http_status"]), ("refused", 410))

    def test_no_answer_in_time(self):
        gate = threading.Event()
        self.addCleanup(gate.set)
        program = self.program(sessions=[(200, lambda: gate.wait(20) and {})])
        with mock.patch.dict(os.environ, PAIHUO_HOME=self.dir, PAIHUO_PORT=str(program.port)):
            with self.assertRaises(paihuo_cli.CliError) as caught:
                paihuo_tasks.Service().need("GET", "/sessions", limit=1)
        exc = caught.exception
        self.assertEqual((exc.code, exc.exit_code), ("no_answer", 3))
        self.assertIn("paihuo 1 秒没有回答。", exc.message)

    def test_the_first_question_does_not_take_long(self):
        """A program that takes the connection and is silent holds nobody up."""
        silent = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(silent.close)
        env = {"PAIHUO_HOME": self.dir, "PAIHUO_PORT": str(silent.getsockname()[1])}
        self.assertLessEqual(paihuo_tasks.CHECK_SEC, 10)
        with mock.patch.object(paihuo_tasks, "CHECK_SEC", 1):
            code, _out, err = called("sessions", **env)
        self.assertEqual(code, 3)
        self.assertIn("paihuo 1 秒没有回答。", err)


class LostTest(ServiceCase):
    """The service goes away while the command waits."""

    def lost(self, handle, *args):
        out, err = self.paihuo(*args, code=3)
        self.assertEqual(out, "")
        self.assertIn("[失败] 和 paihuo 的连接断了，它可能停了或在重启。", err)
        self.assertRegex(err, "它回来之后：paihuo wait %s\n" % handle)

    def test_an_answer_that_breaks_off(self):
        sid = running()["sessions"][0]["sid"]
        cut = (200, b'{"sessions": [')
        self.program(start=[(200, running())], wait=[(200, running()), cut])
        self.lost(sid[:12], "run", "cli:say", "x")
        self.program(start=[(200, running())], wait=[cut])
        said = self.json("run", "cli:say", "x", code=3)
        self.assertEqual((said["code"], said["folder"]), ("connection_lost", self.work))
        self.assertRegex(said["run"], "^run-[0-9a-f]{12}-1$")
        self.assertEqual(said["hints"], ["它回来之后：paihuo wait " + sid])
        self.assertEqual(said["sessions"][0]["sid"], sid)

    def test_every_way_to_lose_it_names_the_way_back(self):
        """The work is out. Without a name for it, somebody would hand it out again."""
        first = running()
        sid = first["sessions"][0]["sid"]
        for answer, code, name in (
            ((503, {"error": "paihuo is stopping"}), 3, "not_running"),
            ((401, {"error": "unauthorized"}), 3, "auth_mismatch"),
            ((200, ["x"]), 3, "invalid_answer"),
            ((500, {"error": "internal error"}), 1, "refused"),
            ((200, {"sessions": None, "counts": {}}), 1, "unexpected_error"),
        ):
            for start in ({"start": [(200, first)]}, {"send": [(200, {"sid": sid})]}):
                self.program(wait=[answer], **start)
                args = ("run", "cli:say", "x") if "start" in start else ("send", sid, "x")
                out, err = self.paihuo(*args, code=code)
                self.assertEqual(out, "")
                self.assertIn("接着等：paihuo wait %s\n" % sid[:12], err)
                said = self.json(*args, code=code)
                self.assertEqual((said["code"], said["hints"][-1]), (name, "接着等：paihuo wait " + sid))
                self.assertEqual(said["sessions"][0]["sid"], sid)
                self.assertEqual("run" in said, args[0] == "run")
        cut = (200, b"{")
        self.program(send=[(200, {"sid": sid})], wait=[cut])
        self.lost(sid[:12], "send", sid, "x")
        self.program(start=[(200, {"run": "without its tasks"})])
        said = self.json("run", "cli:say", "x", code=1)
        self.assertEqual(said["hints"], ["接着等：paihuo wait " + said["run"]])

    def test_what_did_not_go_out_has_no_way_back(self):
        stopping = (503, {"error": "paihuo is stopping"})
        self.program(start=[stopping], send=[stopping], wait=[(404, {"error": "run not found"})])
        for args, code in (
            (("run", "cli:say", "x"), 3),
            (("send", "cli-12345678", "x"), 3),
            (("wait", "run-0123456789ab"), 1),
        ):
            said = self.json(*args, code=code)
            self.assertNotIn("paihuo wait", json.dumps(said["hints"], ensure_ascii=False))
            self.assertNotIn("sessions", said)
        # But without an answer nobody knows.
        with mock.patch.object(paihuo_cli, "JSON_MODE", True):
            watch = paihuo_tasks.Watch("run", None, {"run": "run-0123456789ab-1"})
            exc = watch.lost(paihuo_tasks.unreachable("no_answer", "x"))
        self.assertEqual(exc.hints[-1], "接着等：paihuo wait run-0123456789ab-1")

    def test_the_last_question_breaks_off(self):
        """The line that is there already is good enough."""
        over = running(activity="done", status="ok", result="all is well")
        self.program(start=[(200, over)], show=[(200, b"{")])
        self.assertEqual(self.paihuo("run", "cli:say", "x")[0], "all is well\n")
        self.program(start=[(200, over)], show=[(500, {"error": "internal error"})])
        self.assertEqual(self.json("run", "cli:say", "x")["sessions"], over["sessions"])

    def test_before_the_first_answer(self):
        """Nobody knows whether it has begun, but there is a name to ask for."""
        self.program(start=[(200, b"{")])
        self.lost("run-[0-9a-f]{12}-1", "run", "cli:say", "x")
        self.program(send=[(200, b"{")])
        _out, err = self.paihuo("send", "cli-12345678", "x", code=3)
        self.assertIn("消息可能已经发出，先看：paihuo wait cli-12345678", err)

    def interrupted(self, path, *args, **script):
        """Ctrl-C before the service has answered; returns (stdout, stderr)."""
        gate = threading.Event()
        self.addCleanup(gate.set)
        script[path] = [(200, lambda: gate.wait(20) and {})]
        program = self.program(**script)
        proc, said = self.popen(*args)
        self.soon(lambda: "/" + path in program.seen)
        proc.send_signal(signal.SIGINT)
        self.assertEqual(proc.wait(20), 130)
        return said()

    def test_ctrl_c_before_the_first_answer(self):
        out, err = self.interrupted("start", "run", "cli:say", "x")
        self.assertEqual(out, "")
        self.assertRegex(err, "不等了，任务还在做。\n接着等：paihuo wait run-[0-9a-f]{12}-1\n")
        sid = running()["sessions"][0]["sid"]
        out, err = self.interrupted("send", "send", sid, "x")
        way = "先看：paihuo wait "
        self.assertEqual((out, err), ("", "\n不等了，消息可能已经发出。\n%s\n" % (way + sid[:12])))
        out, err = self.interrupted("send", "send", sid, "x", "--json")
        said = json.loads(out)
        self.assertEqual((said["code"], said["hints"], err), ("cancelled", [way + sid], ""))

    def test_ctrl_c_before_the_conclusion_is_there(self):
        """The task is done, and only what it said is missing."""
        done = running(activity="done", status="ok", result="x")
        sid, start = done["sessions"][0]["sid"], [(200, done)]
        out, err = self.interrupted("show", "run", "cli:say", "x", start=start)
        way = "看结论：paihuo wait "
        self.assertEqual(out, "")
        self.assertTrue(err.endswith("\n\n任务已经做完，结论还没显示。\n%s\n" % (way + sid[:12])), err)
        out, err = self.interrupted("show", "run", "cli:say", "x", "--json", start=start)
        said = json.loads(out)
        self.assertEqual((said["exit_code"], said["code"], err), (130, "cancelled", ""))
        self.assertEqual((said["hints"], said["sessions"]), ([way + sid], done["sessions"]))
        self.assertRegex(said["run"], "^run-")

    def test_a_port_that_is_closed(self):
        """For a moment the lock is still held: that is no wrong port."""
        proc, said = self.popen("run", "cli:gate", "x")
        self.soon(lambda: "[派出]" in said()[1])
        self.httpd.shutdown()
        self.httpd.server_close()
        self.assertEqual(proc.wait(30), 3, said())
        self.assertIn("和 paihuo 的连接断了", said()[1])


class LineTest(ServiceCase):
    """`cancel run-…` while a task waits in line. It can be stopped when it begins."""

    def test_it_says_why_it_waits_and_stops_each_task_once(self):
        [first] = running()["sessions"]
        queued = dict(first, id="t2", sid=None, activity="queued", status="queued")
        begun = dict(first, id="t2", sid=first["sid"].replace("cli-1", "cli-2"))
        answers = [[first, queued], [first, queued], [first, begun]]
        program = self.program(
            wait=[(200, {"sessions": rows, "counts": {}}) for rows in answers],
            stop=[(409, {"error": "the command still runs"}), (200, {})],
        )
        out, err = self.paihuo("cancel", "run-0123456789ab-2", code=1)
        self.assertEqual(out, "[停下] cli-22345678\n")
        self.assertEqual(program.seen.count("/stop"), 2)
        self.assertEqual(err.count("还有任务在排队，轮到它才能停"), 1)


class FitTest(ServiceCase):
    """The module and the rest of the command."""

    def test_the_words_are_those_of_the_service(self):
        with open(os.path.join(ROOT, "paihuo.py"), encoding="utf-8") as fh:
            code = fh.read()
        self.assertGreaterEqual(len(paihuo_tasks.EXPLAINED), 12)
        for pattern, _words in paihuo_tasks.EXPLAINED:
            self.assertRegex(code, pattern.lstrip("^"))
        self.assertRegex(code, "but its conclusion could not be fetched: ")
        self.assertEqual(set(paihuo_tasks.OVER), set(self.mod.RUN_DONE))
        self.assertEqual(paihuo_tasks.TASKS_MAX, self.mod.FANOUT_MAX_TASKS)
        self.assertEqual(paihuo_tasks.FETCH_SEC, self.mod.FANOUT_FETCH_SEC)
        self.assertIn('{"error": "%s"}' % paihuo_tasks.STOPPING, code)

    def test_through_main_it_is_the_same(self):
        self.mod.Handler.log_message = lambda *_args: None  # It is in this process.
        env = dict(PAIHUO_PORT=str(self.port), PAIHUO_HOME=self.dir)
        for args, code in ((("run", "cli:say"), 2), (("wait", "cli-ffffffff"), 1), (("targets",), 0)):
            self.assertEqual(called(*args, **env), (code,) + self.paihuo(*args, code=code))
        self.assertFalse(paihuo_cli.JSON_MODE)

    def test_the_environment_can_ask_for_json(self):
        out, err = self.paihuo("run", "cli:say", "x", PAIHUO_JSON="1")
        self.assertEqual((json.loads(out)["sessions"][0]["result"], err), ("x", ""))

    def test_a_missing_module_breaks_only_these_commands(self):
        os.unlink(os.path.join(self.dir, "paihuo_tasks.py"))
        for args in ALL:
            self.assertEqual(self.json(*args, code=1)["code"], "missing_file")
        self.assertIn("重新运行安装脚本", self.paihuo("targets", code=1)[1])
        self.assertIn("paihuo run", self.paihuo("--help")[0])
        self.assertTrue(self.json("status")["ok"])

    def test_the_command_from_another_folder(self):
        """PYTHONSAFEPATH keeps the folder of the script out of sys.path."""
        out, _err = self.paihuo("run", "cli:say", "x", PYTHONSAFEPATH="1")
        self.assertEqual(out, "x\n")
        out, _err = self.paihuo("--json", "run", "cli:say", "x")
        self.assertTrue(json.loads(out)["ok"])

    def test_the_general_help_names_them(self):
        out, _err = self.paihuo("--help")
        for name in paihuo_cli.TASK_COMMANDS:
            self.assertRegex(out, r"(?m)^  paihuo %s\b" % name)
        self.assertEqual(paihuo_cli.TASK_COMMANDS, tuple(paihuo_tasks.COMMANDS))
        self.assertIn("cancel", self.paihuo("runn", code=2)[1])


class InstallTest(unittest.TestCase):
    def test_the_installer_brings_the_module(self):
        home = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-install-"))
        self.addCleanup(shutil.rmtree, home, True)
        folder, tools = os.path.join(home, "paihuo"), os.path.join(home, "bin")
        env = {k: v for k, v in os.environ.items() if not k.startswith("PAIHUO_")}
        env.update(HOME=home, SHELL="/bin/zsh", PAIHUO_PYTHON=sys.executable)
        command = ["bash", os.path.join(ROOT, "install.sh"), "--from", ROOT, "--dir", folder]
        command += ["--bin-dir", tools, "--port", str(free_port())]
        command += ["--no-start", "--no-service", "--no-path-edit", "--json"]
        options = {"env": env, "capture_output": True, "text": True, "timeout": 60}
        done = subprocess.run(command, **options)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue(os.path.isfile(os.path.join(folder, "paihuo_tasks.py")))
        done = subprocess.run([os.path.join(tools, "paihuo"), "sessions", "--json"], **options)
        self.assertEqual(done.returncode, 3, done.stdout + done.stderr)
        self.assertEqual(json.loads(done.stdout)["code"], "not_running")


if __name__ == "__main__":
    unittest.main()
