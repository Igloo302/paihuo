"""For authors: --check-plugin, the example plugin and what docs/plugins.md says."""

import concurrent.futures
import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests import outside
from tests.harness import MISSING, ROOT, STUB_PLUGIN, PluginCase, is_running

EXAMPLE = os.path.join(ROOT, "examples", "plugin-echo")
DOCS = os.path.join(ROOT, "docs", "plugins.md")
SECRET = "fake-secret-1234"
# Runs paihuo.py, which gets a signal in the middle of a wait: when a thread has
# just let go of the lock of a Condition. The first argument says at which one.
SIGNAL_IN_A_WAIT = """
import itertools, os, runpy, signal, sys, threading

number, waits = int(sys.argv[1]), itertools.count(1)
let_go = threading.Condition._release_save

def let_go_and_send(self):
    state = let_go(self)
    if next(waits) == number:
        os.kill(os.getpid(), signal.SIGTERM)
    return state

threading.Condition._release_save = let_go_and_send
del sys.argv[:2]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def run_check(folder, *args):
    """Run the command in this folder; returns (exit code, stdout, stderr)."""
    command = outside.command() or [sys.executable, "-B", os.path.join(folder, "paihuo.py")]
    done = subprocess.run(
        command + list(args),
        cwd=folder,
        # If the server started by mistake, it would refuse this port and end.
        env=dict(os.environ, PAIHUO_PORT="0"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=90,
    )
    return done.returncode, done.stdout.decode("utf-8"), done.stderr.decode("utf-8")


class CommandTest(unittest.TestCase):
    """The real command, in a folder that has nothing but paihuo.py."""

    def setUp(self):
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-test-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        from tests.harness import copy_paihuo_runtime

        copy_paihuo_runtime(self.dir)

    def test_the_example_is_fine_and_nothing_is_left_behind(self):
        for more in ((), ("--target", "loud", "--prompt", "hello there")):
            code, out, err = run_check(self.dir, "--check-plugin", EXAMPLE, *more)
            self.assertEqual((code, err), (0, ""), out)
            self.assertNotIn("FAIL", out)
            self.assertIn("echo 0.1.0, targets: plain, loud", out)
            self.assertIn("\n      Sends back what it is told.", out)
            self.assertIn('initialize: {"protocolVersion": 1}', out)
            self.assertIn('session/new: {"sessionId": "echo-1"}', out)
            self.assertIn("ended when it was told to stop", out)
        self.assertIn("echo, turn 1: HELLO THERE", out)
        self.assertIn("ok    RESULT: words sent back: 2\n", out)
        self.assertIn('"end_turn"', out)
        self.assertRegex(out, "\nReady to use. .*README")
        # No key, no registry, no logs, no lists of targets.
        self.assertEqual(sorted(os.listdir(self.dir)), ["paihuo.py", "paihuo_platform.py"])

    def test_a_key_that_cannot_be_used_does_not_matter(self):
        with open(os.path.join(self.dir, "api-key.txt"), "w"):
            pass
        self.assertEqual(run_check(self.dir, "--check-plugin=" + EXAMPLE)[0], 0)

    def test_a_bad_plugin(self):
        code, out, err = run_check(self.dir, "--check-plugin", "nothing-here")
        self.assertEqual((code, err), (1, ""), out)
        path = os.path.join(self.dir, "nothing-here", "plugin.json")
        self.assertIn("FAIL  there is no " + path, out)
        self.assertEqual(sorted(os.listdir(self.dir)), ["paihuo.py", "paihuo_platform.py"])

    def slow_plugin(self, begin):
        """A plugin whose turn goes on for ever. `begin` is a line of its code."""
        path = os.path.join(self.dir, "slow")
        os.mkdir(path)
        with open(os.path.join(path, "slow.py"), "w") as fh:
            fh.write(
                "import json, os, signal, sys, time\n" + begin + "\n"
                "for number in (1, 2):\n"
                "    sys.stdin.readline()\n"
                "    result = {'protocolVersion': 1, 'sessionId': str(os.getpid())}\n"
                "    print(json.dumps({'id': number, 'result': result}), flush=True)\n"
                "time.sleep(60)\n"
            )
        manifest = {"api": 1, "name": "slow", "version": "1", "targets": ["a"]}
        manifest.update(cmd=sys.executable, args=["slow.py"])
        with open(os.path.join(path, "plugin.json"), "w") as fh:
            json.dump(manifest, fh)
        return path

    @unittest.skipIf(os.name == "nt", "Unix signals and process groups")
    def test_the_plugin_ends_with_a_check_that_is_ended(self):
        """Also if its window is closed, which can send the signal twice."""
        path = self.slow_plugin("signal.signal(signal.SIGTERM, signal.SIG_IGN)")
        turn = ["--prompt", "x"]
        command = ["paihuo.py", "--check-plugin", path]
        self.at_once(
            (command + turn, signal.SIGTERM, False),
            (command + turn, signal.SIGHUP, False),
            (command + turn, signal.SIGHUP, True),
            (command, signal.SIGHUP, False),  # It is waiting for the plugin to end.
        )

    @unittest.skipIf(os.name == "nt", "Unix killpg")
    def test_the_command_paihuo_waits_for_the_end_of_the_plugin(self):
        """This one needs two seconds. Ctrl-C goes to the check too, kill does not."""
        shutil.copy(os.path.join(ROOT, "paihuo_cli.py"), self.dir)
        path = self.slow_plugin("signal.signal(signal.SIGTERM, signal.SIG_IGN)")
        command = ["paihuo_cli.py", "check-plugin", "--dir", self.dir, path]
        command += ["--prompt", "x"]
        self.at_once(*[(command, signal.SIGINT, False, send, 130) for send in (os.killpg, os.kill)])

    @unittest.skipIf(os.name == "nt", "Unix killpg and process groups")
    def test_ctrl_c_with_json_ends_the_plugin_too(self):
        shutil.copy(os.path.join(ROOT, "paihuo_cli.py"), self.dir)
        ignore = "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        note = "open(sys.argv[0] + '.pid', 'w').write(str(os.getpid()) + ';')"
        path = self.slow_plugin(ignore + note)
        command = [sys.executable, os.path.join(self.dir, "paihuo_cli.py")]
        command += ["check-plugin", "--dir", self.dir, "--json", path]
        proc = subprocess.Popen(
            command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True
        )
        self.addCleanup(proc.kill)
        found, noted = "", os.path.join(path, "slow.py.pid")
        while not found.endswith(";"):
            self.assertIsNone(proc.poll())
            time.sleep(0.02)
            if os.path.exists(noted):
                with open(noted) as fh:
                    found = fh.read()
        self.addCleanup(self.kill, int(found[:-1]))
        os.killpg(proc.pid, signal.SIGINT)
        out, err = proc.communicate(timeout=30)
        self.assertFalse(is_running(int(found[:-1])))
        self.assertEqual((proc.returncode, err), (130, b""), out)
        self.assertEqual(json.loads(out.decode("utf-8"))["exit_code"], 130)

    def at_once(self, *checks):
        """end_check() for each of them, side by side: each waits for two seconds."""
        with concurrent.futures.ThreadPoolExecutor(len(checks)) as pool:
            for check, job in [(check, pool.submit(self.end_check, *check)) for check in checks]:
                with self.subTest(check=check):
                    job.result()

    def end_check(self, args, signum, again=False, send=os.killpg, status=1):
        code = (
            # nohup starts the tests with the first one ignored, "&" in a script
            # with the second one.
            "import runpy, signal, sys; signal.signal(signal.SIGHUP, signal.SIG_DFL); "
            "signal.signal(signal.SIGINT, signal.default_int_handler); "
            "sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name='__main__')"
        )
        command = [sys.executable, "-c", code, os.path.join(self.dir, args[0])]
        command += args[1:]
        temporary = tempfile.mkdtemp(dir=self.dir)
        proc = subprocess.Popen(
            command,
            env=dict(os.environ, TMPDIR=temporary),
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.kill)
        pid = None
        while pid is None:
            line = proc.stdout.readline().decode("utf-8")
            self.assertTrue(line)
            found = re.search(r'session/new: .*"sessionId": "(\d+)"', line)
            pid = found and int(found.group(1))
        self.addCleanup(self.kill, pid)
        self.assertTrue(is_running(pid))
        send(proc.pid, signum)
        if "--prompt" in args:
            self.assertIn(b"FAIL  the check was ended", proc.stdout.readline())
        if again:
            send(proc.pid, signum)
        self.assertEqual(proc.wait(timeout=30), status)
        self.assertFalse(is_running(pid))
        self.assertEqual(os.listdir(temporary), [])
        self.assertIn(b"\nNot ready: ", proc.stdout.read())

    def test_a_signal_in_the_middle_of_a_wait(self):
        """An exception in the signal handler would break the lock of that wait."""
        note = "print(os.getpid(), file=open(sys.argv[0] + '.pid', 'w'))"
        path = self.slow_plugin(note)
        temporary = os.path.join(self.dir, "tmp")
        os.mkdir(temporary)
        # From the start of the first thread to the turn.
        for number in range(1, 9):
            with self.subTest(number):
                command = [sys.executable, "-c", SIGNAL_IN_A_WAIT, str(number)]
                command += [os.path.join(self.dir, "paihuo.py"), "--check-plugin", path]
                done = subprocess.run(
                    command + ["--prompt", "x"],
                    env=dict(os.environ, TMPDIR=temporary),
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=60,
                )
                out = done.stdout.decode("utf-8")
                self.assertEqual((done.returncode, done.stderr), (1, b""), out)
                self.assertIn("FAIL  the check was ended before it was done\n", out)
                self.assertIn("\nNot ready: 1 to fix", out)
                self.assertEqual(os.listdir(temporary), [])
        with open(os.path.join(path, "slow.py.pid")) as fh:
            self.assertFalse(is_running(int(fh.read())))  # The last one.

    def test_signals_that_do_not_stop_change_nothing(self):
        """Neither while the plugin ends nor while Python does."""
        command = [sys.executable, os.path.join(self.dir, "paihuo.py")]
        proc = subprocess.Popen(
            command + ["--check-plugin", EXAMPLE, "--prompt", "word " * 500],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(proc.kill)
        while b"session/new" not in proc.stdout.readline():
            self.assertIsNone(proc.poll())
        while proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
        out, err = proc.communicate()
        self.assertEqual((proc.returncode, err), (1, b""), out)
        self.assertEqual(out.count(b"FAIL"), 2, out)  # And in the last line.

    @staticmethod
    def kill(pid):
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def test_a_wrong_command_line(self):
        for args in (
            ["--check-plugin"],
            ["--check-plugin", EXAMPLE, "--prompt"],
            ["--check-plugin", EXAMPLE, "--promt", "x"],
            ["--check-plugin", EXAMPLE, "more"],
            ["--check-plugins", EXAMPLE],
            ["check-plugin", EXAMPLE],
        ):
            code, out, err = run_check(self.dir, *args)
            self.assertEqual((code, out), (1, ""), args)
            self.assertIn("usage: paihuo.py", err)
            self.assertEqual(sorted(os.listdir(self.dir)), ["paihuo.py", "paihuo_platform.py"])

    def test_help_starts_nothing(self):
        for word in ("--help", "-h"):
            code, out, err = run_check(self.dir, word)
            self.assertEqual((code, err), (0, ""))
            self.assertIn("--check-plugin FOLDER", out)
        self.assertEqual(sorted(os.listdir(self.dir)), ["paihuo.py", "paihuo_platform.py"])


class CheckTest(PluginCase):
    """Every kind of finding, on a private copy of the module."""

    def check(self, name=None, prompt=None, folder="echo", args=(), **fields):
        """Install the stub with these fields and check it. Returns (code, text)."""
        if fields or args or not os.path.exists(os.path.join(self.dir, "plugins")):
            heard = os.path.join(self.dir, "heard.txt")
            self.install(folder=folder, args=[STUB_PLUGIN, heard] + list(args), **fields)
        out = io.StringIO()
        path = os.path.join(self.dir, "plugins", folder)
        with contextlib.redirect_stdout(out):
            code = self.mod.check_plugin(path, name, prompt)
        text = out.getvalue()
        self.assertEqual(code, 1 if re.search("(?m)^FAIL ", text) else 0, text)
        return code, text

    def fails(self, words, *args, **options):
        code, text = self.check(*args, **options)
        self.assertEqual(code, 1, text)
        self.assertRegex(text, words)
        return text

    def test_a_good_plugin(self):
        code, text = self.check(prompt="hi")
        self.assertEqual(code, 0, text)
        self.assertIn("text  plain heard: hi\n      RESULT: turn 1\n", text)
        self.assertNotIn("note", text)
        meta = json.loads(self.messages()[1])["params"]["_meta"]
        self.assertEqual(meta, {"paihuo": {"target": "plain", "permission": "readonly"}})

    def test_every_problem_of_the_manifest_at_once(self):
        fields = {"api": 2, "version": MISSING, "targets": [], "env": ["A B", "NOT_SET"]}
        code, text = self.check(homepage="x", icon="y", **fields)
        self.assertEqual(code, 1)
        for word in ("api is 2", "version", "targets", "env"):
            self.assertRegex(text, "FAIL  " + word)
        for word in ("homepage", "icon", "NOT_SET"):
            self.assertRegex(text, "note  " + word)
        self.assertIn("4 to fix", text)
        self.assertEqual(self.messages(), [])  # It is not even started.

    def test_the_folder_counts_only_where_paihuo_looks_for_it(self):
        self.fails('the name is "echo", but its folder is called other', folder="other")
        elsewhere = os.path.join(self.dir, "my-repo")
        shutil.move(os.path.join(self.dir, "plugins", "other"), elsewhere)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(self.mod.check_plugin(elsewhere), 0)
        self.assertRegex(out.getvalue(), "note  .* has to be called echo")

    def test_variables_are_named_and_never_shown(self):
        with open(self.mod.NODES_PATH, "w") as fh:
            json.dump([{"name": "box", "token_env": "BOX_KEY"}], fh)
        fake = {"ECHO_TOKEN": SECRET, "BOX_KEY": SECRET + "-box"}
        fields = {"env": ["ECHO_TOKEN", "NOT_SET", "BOX_KEY"], "targets": ["tell"]}
        with mock.patch.dict(os.environ, fake):
            os.environ.pop("NOT_SET", None)
            code, text = self.check(prompt="hi", args=["tell"], **fields)
            _code, crash = self.check(args=["crash"], **fields)
        self.assertEqual(code, 0, text)
        self.assertIn("note  NOT_SET in env is not set here", text)
        self.assertIn("note  BOX_KEY in env is one that no plugin ever gets", text)
        self.assertEqual(text.count("my key is [token]"), 3, text)
        self.assertFalse(SECRET in text + crash)

    def check_with(self, token, **options):
        """What a check says if ECHO_TOKEN has this value."""
        fields = dict({"env": ["ECHO_NAME", "ECHO_TOKEN"]}, **options)
        with mock.patch.dict(os.environ, ECHO_NAME="alice", ECHO_TOKEN=token):
            return self.check(prompt="hi", args=["tell"], **fields)[1]

    def test_a_value_that_begins_with_another_one_is_hidden(self):
        text = self.check_with("alice:" + SECRET, targets=["die"])
        self.assertIn("my key is [token]\n", text)
        self.assertFalse(SECRET in text)

    def test_a_value_of_several_lines_is_hidden(self):
        for target in ("die", "tell"):
            text = self.check_with("--- begin ---\nline-one\nline-two", targets=[target])
            self.assertIn("my key is [token]\n", text)
            self.assertFalse("line-" in text or "begin" in text)

    def test_a_value_at_the_cut_of_stderr_is_hidden(self):
        # "it broke" and its two line breaks leave room for a half of the value.
        self.mod.ACP_STDERR_TAIL = 10 + len(SECRET) // 2
        text = self.check_with(SECRET, targets=["die"])
        self.assertIn("it broke", text)
        self.assertFalse(SECRET[-4:] in text)

    def test_a_value_in_json_is_hidden(self):
        text = self.check_with('p\u00e4"' + SECRET, targets=["plain"])
        self.assertIn('"login": "[token]"', text)
        self.assertFalse(SECRET in text)

    def test_an_argument_that_is_taken_for_a_path(self):
        heard = os.path.join(self.dir, "heard.txt")
        path = self.install(args=[STUB_PLUGIN, heard, "--config=./x.json", "-u"])
        code, text = self.check()
        self.assertEqual((code, text.count("note")), (0, 1), text)
        wanted = '"--config=./x.json" in args is taken for a path, but there is no '
        self.assertIn(wanted + os.path.join(path, "--config=./x.json"), text)

    def test_a_target_that_is_not_there(self):
        self.fails('no target "other"', "other")
        self.assertEqual(self.messages(), [])

    def test_a_plugin_that_does_not_start(self):
        self.fails(
            r"FAIL  .*exit code 3\)\nnote  it wrote to stderr.*:\n      the app is not installed",
            args=["crash"],
        )
        self.fails("nothing-here", cmd="./nothing-here")
        self.fails("protocol version 2, not 1", args=["v2"])
        self.fails("sessionId", args=["no-session"])

    def test_a_plugin_that_does_not_answer(self):
        self.mod.ACP_INIT_TIMEOUT_SEC = 0.5
        path = self.install(args=["sleep.py"])
        with open(os.path.join(path, "sleep.py"), "w") as fh:
            fh.write("import time\ntime.sleep(60)\n")
        self.fails("initialize timed out.*flushed")

    def test_a_signal_that_comes_before_the_plugin_starts(self):
        self.mod.PluginCheck.ending = True
        text = self.fails("FAIL  the check was ended before it was done", prompt="hi")
        self.assertIn("\nNot ready: 1 to fix", text)

    def test_a_signal_in_the_middle_of_a_turn(self):
        """Its log can be large by then, and nobody wants it read any more."""
        check = self.mod.PluginCheck
        append = check._append_turn_text

        def append_and_end(client, *args):
            append(client, *args)
            check.ending = True

        check._append_turn_text = append_and_end
        with mock.patch.object(self.mod, "read_acp_log") as read:
            self.fails("the check was ended", prompt="hi", targets=["hang"])
        read.assert_not_called()

    def test_a_signal_while_the_plugin_does_not_read(self):
        """Something it has started can still hold its stdin open when it is dead."""
        path = self.install(args=["busy.py"])
        with open(os.path.join(path, "busy.py"), "w") as fh:
            fh.write(
                "import json, subprocess, sys, time\n"
                "wait = [sys.executable, '-c', 'import time; time.sleep(60)']\n"
                "null = {'stdout': subprocess.DEVNULL, 'stderr': subprocess.DEVNULL}\n"
                "child = subprocess.Popen(wait, start_new_session=True, **null)\n"
                "for number in (1, 2):\n"
                "    sys.stdin.readline()\n"
                "    result = {'protocolVersion': 1, 'sessionId': str(child.pid)}\n"
                "    print(json.dumps({'id': number, 'result': result}), flush=True)\n"
                "time.sleep(60)\n"
            )
        check, clients = self.mod.PluginCheck, []
        send = check._send

        def send_and_end(client, obj, timeout=None):
            if obj.get("method") == "session/prompt":
                self.addCleanup(CommandTest.kill, int(client.acp_session_id))
                clients.append(client)
                check.ending = True
            send(client, obj, timeout)

        check._send = send_and_end
        # More than a pipe takes.
        self.fails("the check was ended", prompt="word " * 60000)
        self.assertFalse(clients[0].talker.is_alive())

    def test_a_turn_that_fails(self):
        self.fails("the turn failed: .*rate limited", prompt="hi", targets=["limit"])
        self.fails("the turn failed: .*exit code 5", prompt="hi", targets=["die"])

    def test_a_turn_with_mistakes(self):
        self.fails("no text came", prompt="hi", targets=["mute"])
        self.fails("needs a stopReason", prompt="hi", targets=["odd"])

    def test_a_turn_without_an_answer_that_ends_as_documented(self):
        code, text = self.check(prompt="hi", targets=["refusal"])
        self.assertEqual(code, 0, text)
        self.assertIn('ok    the turn ended with "refusal"', text)
        self.assertIn('note  no RESULT: line, so the result is "FAIL refusal"\n', text)

    def test_a_plugin_that_leaves_after_its_turn(self):
        self.fails("multi_turn has to be false", prompt="hi", targets=["leave"])
        code, text = self.check(prompt="hi", targets=["leave"], multi_turn=False)
        self.assertEqual(code, 0, text)

    def test_a_plugin_that_does_not_stop(self):
        text = self.fails("had to kill it", prompt="hi", targets=["pid"], args=["stubborn"])
        pid = int(re.search(r"RESULT: (\d+)", text).group(1))
        self.assertFalse(is_running(pid))

    def test_notes_about_what_paihuo_skips_or_refuses(self):
        code, text = self.check(prompt="hi", targets=["garbage"])
        self.assertEqual(code, 0, text)
        self.assertIn("note  5 lines on stdout were no messages", text)
        code, text = self.check(prompt="hi", targets=["ask"])
        self.assertEqual(code, 0, text)
        self.assertIn("note  it asks for a permission; the check gives none", text)
        self.assertIn("RESULT: reject_once", text)

    def test_files_that_are_handed_back(self):
        name = "a " + "b" * 80 + ".png"
        good = "file://$F/" + name.replace(" ", "%20")
        orders = {"make": [name], "hand": [good, "file://$F/none.png", None]}
        with contextlib.redirect_stderr(io.StringIO()):
            text = self.fails(
                "2 to fix", prompt=json.dumps(orders), targets=["files"], files=True
            )
        self.assertRegex(
            text, "(?m)^ok    file: file:///.*/logs/files/acp-check/a%20b{80}.png$"
        )
        why = (
            'plugin.json needs "files": true, and the file has to be in '
            "_meta.paihuo.files; for the address and the limits see "
            '"Handing back files" in docs/plugins.md'
        )
        for uri in ("file:///.*/logs/files/acp-check/none.png", ""):
            self.assertRegex(text, "(?m)^FAIL  %s: %s$" % (uri, re.escape(why)))
        code, text = self.check(prompt=json.dumps(dict(orders, hand=[good])))
        self.assertEqual(code, 0, text)

    def test_a_file_without_the_field_in_the_manifest(self):
        prompt = json.dumps({"hand": ["file://" + DOCS]})
        self.fails("FAIL  file://.*/plugins.md: .* needs", prompt=prompt, targets=["files"])

    def test_the_installation_is_left_alone(self):
        sid = self.start("acp:ok")
        self.wait(sid)
        with open(self.mod.REGISTRY_PATH) as fh:
            registry = fh.read()
        logs = os.path.join(self.dir, "logs")
        before = sorted(os.listdir(self.dir)), sorted(os.listdir(logs))
        done = run_check(self.dir, "--check-plugin", EXAMPLE, "--prompt", "hi")
        self.assertEqual((done[0], done[2]), (0, ""), done[1])
        self.assertEqual((sorted(os.listdir(self.dir)), sorted(os.listdir(logs))), before)
        with open(self.mod.REGISTRY_PATH) as fh:
            self.assertEqual(fh.read(), registry)


class ExampleTest(PluginCase):
    """examples/plugin-echo, copied and enabled as the README says."""

    def setUp(self):
        super().setUp()
        with open(os.path.join(ROOT, "README.md"), encoding="utf-8") as fh:
            readme = fh.read()
        self.section = readme.split("\n## 插件")[1].split("\n## ")[0]
        self.commands = re.findall(r"```bash\n(.*?)```", self.section, re.S)

    def bash(self, script):
        script = script.replace("127.0.0.1:8977", "127.0.0.1:%d" % self.port)
        script = script.replace("python3 paihuo.py", "'%s' paihuo.py" % sys.executable)
        done = subprocess.run(
            ["bash", "-c", script], cwd=self.dir, capture_output=True, timeout=90
        )
        self.assertEqual((done.returncode, done.stderr), (0, b""), script)
        return done.stdout.decode("utf-8")

    def enable_as_told(self):
        self.bash(self.commands[0])
        [config] = re.findall(r"```json\n(.*?)```", self.section, re.S)
        self.write_enabled(config)

    def test_the_commands_of_the_readme(self):
        _copy, use, check = self.commands
        self.enable_as_told()
        said = self.bash(use)
        targets, end = json.JSONDecoder().raw_decode(said)
        self.assertEqual(targets["plugins"], {"echo": "ok"})
        sid = json.loads(said[end:])["sid"]
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.result(sid)["result"], "words sent back: 1")
        self.assertIn("Ready to use", self.bash(check))

    def test_it_uses_the_model_and_remembers_its_turns(self):
        self.enable_as_told()
        status, payload = self.try_start("echo:loud", model="big", effort="high")
        self.assertEqual((status, payload["ignored"]), (200, ["effort"]), payload)
        sid = payload["sid"]
        self.wait(sid)
        self.assertEqual(self.show(sid)["items"][0]["text"], "echo (big), turn 1: HELLO ")
        self.call("POST", "/send", {"sid": sid, "text": "one two"})
        self.assertEqual(self.wait(sid), "waiting_for_input")
        self.assertEqual(self.show(sid)["items"][0]["text"], "echo (big), turn 2: ONE TWO ")
        self.assertEqual(self.result(sid)["result"], "words sent back: 2")

    def test_it_answers_in_pieces_and_can_be_cancelled(self):
        self.enable_as_told()
        sid = self.start("echo:plain", text="word " * 5000)
        self.until(lambda: len(self.show(sid)["markdown"].split()) > 5)
        client = self.mod.ACP_LIVE[sid]
        self.mod.ACP_CANCEL_WAIT_SEC = 30
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assertEqual(self.wait(sid), "done")
        self.assertEqual(self.result(sid)["result"], "FAIL stopped")
        self.assertIsNotNone(client.proc.poll())

    def test_it_says_that_a_turn_was_cancelled_and_ends_with_stdin(self):
        proc = subprocess.Popen(
            [sys.executable, os.path.join(EXAMPLE, "echo.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        self.addCleanup(proc.stdout.close)
        self.addCleanup(proc.kill)

        def tell(method, **fields):
            line = json.dumps(dict({"jsonrpc": "2.0", "method": method}, **fields))
            proc.stdin.write(line.encode("utf-8") + b"\n")
            proc.stdin.flush()

        def hear():
            return json.loads(proc.stdout.readline())

        tell("initialize", id=1, params={})
        self.assertEqual(hear()["result"], {"protocolVersion": 1})
        tell("session/new", id=2, params={"cwd": "/", "mcpServers": []})
        session = hear()["result"]
        prompt = [{"type": "text", "text": "word " * 5000}]
        tell("session/prompt", id=3, params=dict(session, prompt=prompt))
        self.assertEqual(hear()["method"], "session/update")
        tell("session/cancel", params=session)
        while True:
            message = hear()
            if "id" in message:
                break
        self.assertEqual((message["id"], message["result"]), (3, {"stopReason": "cancelled"}))
        tell("no/such/thing", id=4)
        self.assertEqual(hear()["error"]["code"], -32601)
        tell("session/prompt", id=5, params=dict(session, prompt=prompt))
        hear()
        proc.stdin.close()  # In the middle of a turn, as if paihuo had died.
        proc.stdout.read()
        self.assertEqual(proc.wait(timeout=30), 0)


class DocsTest(PluginCase):
    """What an author reads has to be what paihuo does."""

    def setUp(self):
        super().setUp()
        with open(DOCS, encoding="utf-8") as fh:
            self.chinese, self.english = fh.read().split("\n## English\n")
        self.halves = (self.chinese, self.english)

    def test_both_languages_show_the_same(self):
        for pattern in (r"```json\n(.*?)```", r"```text\n(.*?)```"):
            found = [re.findall(pattern, half, re.S) for half in self.halves]
            self.assertTrue(found[0])
            self.assertEqual(*found)
        for pattern in (r"(?m)^### ", r"(?m)^- ", r"(?m)^\| ", r"(?m)^\d\. "):
            counts = [len(re.findall(pattern, half)) for half in self.halves]
            self.assertEqual(*counts, pattern)

    def test_the_manifest_has_every_field_and_is_good(self):
        manifest = re.search(r"```json\n(.*?)```", self.english, re.S).group(1)
        self.assertEqual(tuple(json.loads(manifest)), self.mod.PLUGIN_FIELDS)
        self.write_manifest("echo", manifest)
        self.enable("echo")
        self.assertEqual(self.states(), {"echo": "ok"})
        rows = [re.findall(r"(?m)^\| `(\w+)` \| (是|否|yes|no) \|", h) for h in self.halves]
        for found in rows:
            self.assertEqual(tuple(name for name, _ in found), self.mod.PLUGIN_FIELDS)
        needed = [name for name, word in rows[1] if word == "yes"]
        for name in self.mod.PLUGIN_FIELDS:
            self.install(folder="echo", **{name: MISSING})
            answer = self.mod.load_plugins()[0]
            self.assertEqual("problem" in answer, name in needed, name)

    def test_the_names_are_those_of_the_code(self):
        for half in self.halves:
            for name in self.mod.PLUGIN_ENV + self.mod.PLUGIN_RESERVED:
                self.assertIn("`%s`" % name, half)

    def test_every_message_of_the_session_is_the_real_one(self):
        """A plugin that plays its part of the page, line by line."""
        [script] = re.findall(r"```text\n(.*?)```", self.english, re.S)
        path = self.write_manifest("echo", "")
        with open(os.path.join(path, "play.py"), "w", encoding="utf-8") as fh:
            fh.write(
                "import sys\n"
                "for line in open(sys.argv[1], encoding='utf-8'):\n"
                "    if line[0] == '\\u2190':\n"
                "        sys.stdout.buffer.write(line[2:].encode('utf-8'))\n"
                "        sys.stdout.buffer.flush()\n"
                "    else:\n"
                "        heard = sys.stdin.readline()\n"
                "        with open(sys.argv[2], 'a') as out:\n"
                "            out.write(heard)\n"
                "sys.stdin.read()\n"
            )
        with open(os.path.join(path, "script.txt"), "w", encoding="utf-8") as fh:
            fh.write(script)
        self.heard = os.path.join(self.dir, "heard.txt")
        self.add(args=["play.py", "./script.txt", self.heard], accepts=["model"])
        task = re.search(r'`(\{"target": .*?\})`', self.english).group(1)
        status, payload = self.call("POST", "/start", json.loads(task))
        self.assertEqual(status, 200, payload)
        self.assertEqual(self.wait(payload["sid"]), "waiting_for_input")
        self.assertEqual(self.result(payload["sid"])["result"], "words sent back: 1")
        said = self.show(payload["sid"])["items"][0]["text"]
        self.assertEqual(said, "echo (big), turn 1: Hello ")
        told = [line[2:] for line in script.splitlines() if line[0] == "→"]
        folder = json.dumps(os.path.join(self.dir, "workspace"))
        told = [line.replace('"/Users/me/paihuo/workspace"', folder) for line in told]
        self.assertEqual(self.messages(), told)

    def test_the_example_gives_every_answer_of_the_session(self):
        [script] = re.findall(r"```text\n(.*?)```", self.english, re.S)
        told, said = (
            [line[2:] for line in script.splitlines() if line[0] == arrow]
            for arrow in "→←"
        )
        proc = subprocess.Popen(
            [sys.executable, os.path.join(EXAMPLE, "echo.py")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        self.addCleanup(proc.communicate)
        proc.stdin.write(("\n".join(told) + "\n").encode("utf-8"))
        proc.stdin.flush()
        given = [""]
        while "stopReason" not in given[-1]:
            given.append(proc.stdout.readline().decode("utf-8").rstrip("\n"))
            self.assertTrue(given[-1])
        self.assertEqual(given[1:], said)

    def test_a_file_is_handed_back_as_shown(self):
        [line] = re.findall(r'(?m)^\{.*"resource_link".*$', self.english)
        target = {"permission": "work", "files": True}
        client = self.mod.AcpClient("acp-1", target, "/")
        path = os.path.join(self.dir, "logs", "files", "acp-1", "my cat.png")
        os.makedirs(os.path.dirname(path))
        with open(path, "w"):
            pass
        client._dispatch(json.loads(line.replace("/Users/me/paihuo", self.dir)))
        self.assertEqual(client.files, [path])

    def test_the_limits_of_files_are_those_of_the_code(self):
        limits = self.mod.FILES_MAX, self.mod.FILES_CHARS_MAX
        words = "一轮最多 %d 个；所有路径写成 JSON，一共最多 %d 个字符"
        self.assertIn(words % limits, self.chinese)
        words = "At most %d in a turn; all paths together, written as JSON, at most %d characters"
        self.assertIn(words % limits, self.english)

    def test_the_address_of_any_file_is_made_as_the_page_says(self):
        [ways] = {tuple(re.findall(r"`(pathlib\..*?)`", half)) for half in self.halves}
        self.assertEqual(ways, ("pathlib.Path(path).as_uri()",))
        folder = os.path.join(self.dir, "a #1? 100%25")
        os.mkdir(folder)
        for sign in map(chr, set(range(32, 127)) - {ord("/")}):
            path = os.path.join(folder, "\u732b%s20.png" % sign)
            with open(path, "w"):
                pass
            uri = pathlib.Path(path).as_uri()
            self.assertEqual(self.mod.handed_file({"uri": uri}, folder), path)

    def test_the_request_for_a_permission_is_answered_as_shown(self):
        lines = re.findall(r'(?m)^\{"jsonrpc": "2.0", "id": "ask-1".*$', self.english)
        asked, answered = map(json.loads, lines)
        for permission, option in (("work", "yes"), ("readonly", "no")):
            client = self.mod.AcpClient("acp-x", {"permission": permission}, "/")
            sent = []
            client._answer = sent.append
            client._dispatch(asked)
            answered["result"]["outcome"]["optionId"] = option
            self.assertEqual(sent, [answered])


if __name__ == "__main__":
    unittest.main()
