"""The TypeScript version in ts/: its own tests, and that it does not drift away from paihuo.py."""

import concurrent.futures
import glob
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests import outside
from tests.conformance.lifecycle import checks
from tests.conformance.lifecycle.command import visit
from tests.harness import ROOT, ServerCase, free_port, is_running
from tests.test_installer import _isolated_env

TS = os.path.join(ROOT, "ts")
TESTS = os.path.join(TS, "test")
# Each is a script that prints what is in the file next to it.
VECTORS = ("vectors", "core_vectors", "http_vectors", "cli_vectors")
LIMIT = 240  # Seconds for one file. The slowest takes half a minute.
TEST_LIMIT = 200  # For one test. The slowest takes 15 seconds, and a minute on slow processors.
SIDE_BY_SIDE = 3  # Most of the time they wait.
# Tests of the Python version that this one passes too, see tests/outside.py. Each step makes the list longer.
# Left out are those that try no server, those that start paihuo.py all the same, and those that some systems skip.
# Of what ts/test compares with paihuo.py itself (requests, prompts, outcomes, spellings of folders) there are only a few.
OUTSIDE = {
    "test_acp_only.AcpOnlyTest": """
        targets_lists_acp_without_island""",
    "test_cli.CliTest": """
        a_failing_command_is_reported a_timeout_ends_the_command_and_keeps_its_output archive_ends_and_hides_a_job
        commands_do_not_run_next_to_the_key_file concurrent_starts_respect_the_limit long_output_stays_valid_json
        odd_json_ends_the_session send_and_resume_are_refused stop_has_taken_effect_when_it_returns
        targets_and_sessions_work_without_island the_conclusion_is_extracted""",
    "test_cli_dsh.DshTest": """
        it_goes_on_after_a_stop it_goes_on_and_only_reads_in_every_turn show_has_a_long_answer_once show_has_its_words_once
        the_reason_of_a_failure""",
    "test_cli_progress.CliProgressTest": """
        a_child_left_behind_does_not_hold_the_session a_command_that_cannot_start_leaves_the_reason_in_the_log
        a_half_written_character_does_not_break_show a_half_written_result_line_is_not_a_result
        a_removed_stderr_log_does_not_fail_the_session a_stopped_session_ends_after_its_children invalid_utf8_is_replaced
        logs_are_private_from_the_start output_can_be_read_while_the_command_runs stop_ends_the_group_and_keeps_the_output
        the_last_line_may_come_from_a_child""",
    "test_cli_prompt.FailureResultTest": """
        a_stopped_command_is_not_reported_as_a_success a_timeout_is_not_hidden_by_a_result_line""",
    "test_cli_sessions.CliRestartTest": """
        a_command_that_outlives_a_crash_comes_first a_conversation_goes_on_after_a_restart""",
    "test_cli_sessions.RefusalTest": """
        a_target_without_resume_is_as_before the_folder_is_checked_again without_an_id_there_is_nothing_to_go_on_with""",
    "test_cli_sessions.ShowTest": """
        a_target_without_resume_shows_its_json show_has_the_words_and_the_log_the_json
        without_words_it_shows_the_output_once_it_is_over""",
    "test_cli_sessions.TurnTest": """
        a_turn_has_nothing_of_the_one_before an_agent_that_goes_on_under_another_id_is_followed
        it_goes_on_after_a_stop_and_a_failure it_goes_on_after_a_timeout of_several_messages_only_one_wins
        only_a_first_turn_that_never_began_leaves_no_conversation the_agent_behind_a_wrapper_has_time_too
        three_turns_with_the_same_rights""",
    "test_cli_tasks.CancelTest": """
        without_a_word_the_service_goes_on""",
    "test_cli_tasks.ListTest": """
        no_targets sessions targets the_time_is_that_of_this_computer""",
    "test_cli_tasks.RunTest": """
        a_folder_that_is_not_allowed no_wait_and_no_start one_target_prints_only_its_conclusion the_folder_we_stand_in_is_gone""",
    "test_cli_tasks.ShowTest": """
        a_line_that_is_too_long a_reader_that_leaves a_task_that_goes_on failed_and_unknown""",
    "test_cli_tasks.WaitTest": """
        what_nobody_knows what_was_given""",
    "test_cli_tasks.WordsTest": """
        a_target_with_an_unusual_name a_text_that_is_an_option a_text_that_is_too_long a_text_without_quotes_starts_nothing help
        options_may_stand_anywhere the_text_from_standard_input""",
    "test_details.CliDetailsTest": """
        a_timeout_keeps_the_exit_code_of_the_process the_time_and_the_exit_code_of_a_command the_time_so_far_while_it_runs""",
    "test_details.EveryTargetTest": """
        show_keeps_the_numbers_out_of_the_content""",
    "test_fanout.FanoutTest": """
        legacy_run_unchanged_and_summary_opt_in multi_sid_wait_window_timeout_returns_completed_results""",
    "test_folder.DefaultFolderTest": """
        a_link_is_followed_before_the_task_starts a_task_runs_in_the_folder_it_names
        the_session_list_names_the_folder_as_the_project without_a_folder_a_task_runs_in_the_workspace""",
    "test_folder.ListedFolderTest": """
        a_listed_folder_and_what_is_below_it_are_allowed paihuos_own_folder_is_always_refused
        the_chrome_profile_is_always_refused""",
    "test_http.HttpTest": """
        a_large_request_with_a_wrong_key_still_sees_its_401 a_readable_key_file_is_tightened
        a_wrong_key_is_refused_before_the_body_is_there health_needs_no_key_and_everything_else_does""",
    "test_limits.TimeoutTest": """
        a_cli_target_can_have_a_shorter_limit a_long_limit_does_not_keep_a_stopped_job an_entry_with_a_bad_timeout_is_skipped""",
    "test_mcp.McpTest": """
        a_body_may_come_in_chunks initialize_ping_and_tools_list notifications_and_batches""",
    "test_mcp_routes.RouteTest": """
        every_route_has_a_tool without_island""",
    "test_restart.RestartTest": """
        a_half_written_result_is_not_a_result_after_a_crash""",
    "test_sessions.ResultTest": """
        a_command a_command_that_is_ended lines_written_after_the_end_do_not_change_it""",
}
# The checks of a router's own folder with cli: targets alone. The other kinds have no step yet.
ONLY_CLI = {
    "EVERY": ("cli:plain",), "HASTY": ("cli:hasty",), "HELD": ("cli:plain",), "IDLE": (), "TALKS": ("cli:plain", "cli:own-id"),
    "TURNS": (("cli:plain", "fail"), ("cli:plain", "hello")),
}
NOT_YET = ("readonly",)  # No command asks for a permission.
# What the shell of a developer may have, and what would change the tests.
NOT_FOR_NODE = ("NODE_OPTIONS", "NODE_TEST_CONTEXT", "NODE_EXTRA_CA_CERTS", "SSL_CERT_FILE")


def version_of(node):
    """Such as (22, 18, 0), or None if it does not say."""
    try:
        done = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    found = re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)\S*", done.stdout.strip())
    return found and tuple(map(int, found.groups()))


def runs_typescript(version):
    """Since 22.18 and 23.6 Node takes the types out of a .ts file without being asked to."""
    return (22, 18) <= version < (23,) or version >= (23, 6)


def find_node(oldest=sys.version_info < (3, 10)):
    """(path, version) of a Node that can run the tests, or (None, why there is none).

    The runners of GitHub have several, and not always a new one on the PATH. The
    jobs with an old Python take the oldest that can do it and the others the
    newest, so both ends of what ts/package.json promises are tried on each system.
    """
    cache = os.environ.get("RUNNER_TOOL_CACHE") or os.devnull
    nodes = glob.glob(os.path.join(glob.escape(cache), "node", "*", "*", "bin", "node"))
    nodes += filter(None, [shutil.which("node")])
    known = [(version_of(node), node) for node in nodes]
    known = sorted(pair for pair in known if pair[0])
    fitting = [pair for pair in known if runs_typescript(pair[0])]
    if fitting:
        version, node = fitting[0 if oldest else -1]
        return node, version
    found = ", ".join("%d.%d.%d" % version for version, _node in known) or "none"
    return None, "needs Node 22.18 or newer; found: " + found


def run_file(node, path, env):
    """None if all tests of a file pass, else what they have said."""
    # A test that hangs ends by itself first, and so it can still clean up.
    command = [node, "--test", "--test-timeout=%d" % (TEST_LIMIT * 1000), path]
    options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
    with subprocess.Popen(command, cwd=TS, env=env, start_new_session=True, **options) as proc:
        late = ""
        try:
            said = proc.communicate(timeout=LIMIT)[0]
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)  # The tests are in a process of their own.
            said = proc.communicate()[0]
            late = "no end after %g seconds\n" % LIMIT
    if proc.returncode == 0 and not late:
        return None
    return late + said.decode("utf-8", "replace")


# Stands for a server: it writes down that it has started, and needs a moment before it listens.
STAND_IN = """
import os, signal, sys, time
signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
with open("started", "a") as fh:
    fh.write("x")
time.sleep(0.3)
sys.stderr.write("paihuo listening on http://127.0.0.1:%s\\n" % os.environ["PAIHUO_PORT"])
sys.stderr.flush()
signal.pause()
"""


class OutsideTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="paihuo-ts-outside-")
        self.addCleanup(shutil.rmtree, self.dir)
        command = {"PAIHUO_TEST_SERVER": shlex.join([sys.executable, "-c", STAND_IN])}
        patch = mock.patch.dict(os.environ, command)
        patch.start()
        self.addCleanup(patch.stop)
        self.server = outside.Server(self.dir, free_port())
        self.addCleanup(self.server.end)

    def started(self):
        with open(os.path.join(self.dir, "started"), encoding="utf-8") as fh:
            return len(fh.read())

    def test_threads_that_ask_at_the_same_time_start_one_server(self):
        self.assertEqual(set(ServerCase.together(8, self.server.port)), {self.server.wanted})
        self.assertEqual(self.started(), 1)

    def test_a_thread_that_asks_after_the_test_starts_none(self):
        self.server.port()
        self.server.end()
        self.server.port()
        self.assertEqual(self.started(), 1)
        early = outside.Server(self.dir, free_port())
        early.end()
        early.port()
        self.assertIsNone(early.proc)


# This class and the next two take a minute or two each. They are three so that they run side by side:
# tests/side_by_side.py has a time limit for each class.
class NodeTest(unittest.TestCase):
    def test_the_tests_of_the_typescript_version(self):
        node, version = find_node()
        if node is None:
            self.skipTest(version)
        if os.environ.get("CI"):
            sys.stderr.write("Node %d.%d.%d: %s\n" % (version + (node,)))  # stdout is not shown.
        env = {name: value for name, value in os.environ.items() if name not in NOT_FOR_NODE}
        env["PYTHON"] = sys.executable

        files = sorted(glob.glob(os.path.join(glob.escape(TESTS), "*.test.ts")))
        self.assertGreaterEqual(len(files), 20)
        with concurrent.futures.ThreadPoolExecutor(SIDE_BY_SIDE) as pool:
            for path, said in zip(files, pool.map(lambda path: run_file(node, path, env), files)):
                with self.subTest(os.path.basename(path)):
                    self.assertIsNone(said, said)

    def test_a_node_that_can_run_them_is_found(self):
        folder = tempfile.mkdtemp(prefix="paihuo-ts-node-")
        self.addCleanup(shutil.rmtree, folder)

        def fake(place, version):
            os.makedirs(os.path.join(folder, place))
            path = os.path.join(folder, place, "node")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("#!/bin/sh\necho %s\n" % version)
            os.chmod(path, 0o755)
            return path

        fake("old", "v20.19.0")
        fake("broken", "")
        new = fake("new", "v24.1.0")
        cache = os.path.join(folder, "cache")
        env = {"PATH": os.path.join(folder, "old"), "RUNNER_TOOL_CACHE": cache}
        with mock.patch.dict(os.environ, env):
            why = "needs Node 22.18 or newer; found: 20.19.0"
            self.assertEqual(find_node(), (None, why))
            fake("cache/node/18.20.8/x64/bin", "v18.20.8")
            oldest = fake("cache/node/22.20.0/x64/bin", "v22.20.0")
            self.assertEqual(find_node(), (oldest, (22, 20, 0)))
            newest = fake("cache/node/24.11.1/x64/bin", "v24.11.1")
            for path in ("old", "new"):
                os.environ["PATH"] = os.path.join(folder, path)
                self.assertEqual(find_node(oldest=True), (oldest, (22, 20, 0)))
                self.assertEqual(find_node(oldest=False), (newest, (24, 11, 1)))
            os.environ["RUNNER_TOOL_CACHE"] = os.path.join(folder, "none")
            self.assertEqual(find_node(), (new, (24, 1, 0)))
            os.environ.update(PATH=os.path.join(folder, "broken"), RUNNER_TOOL_CACHE="")
            self.assertEqual(find_node(), (None, why.replace("20.19.0", "none")))

    def test_a_file_that_fails_or_hangs(self):
        node, version = find_node()
        if node is None:
            self.skipTest(version)
        folder = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-ts-node-"))
        self.addCleanup(shutil.rmtree, folder)

        def said(script):
            path = os.path.join(folder, "x.test.ts")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write('import { test } from "node:test";\n' + script)
            return run_file(node, path, dict(os.environ))

        self.assertIsNone(said('test("good", () => {});'))
        self.assertIn("a reason", said('test("bad", () => { throw new Error("a reason"); });'))
        with mock.patch.dict(globals(), LIMIT=5):
            script = 'console.log("pid " + process.pid); setInterval(() => {}, 1000); test("x", () => {});'
            late = said(script)
        self.assertIn("no end after 5 seconds", late)
        pid = re.search(r"pid (\d+)$", late, re.M)
        self.assertIsNotNone(pid, late)
        deadline = time.monotonic() + 10
        while is_running(int(pid.group(1))) and time.monotonic() < deadline:
            time.sleep(0.02)  # It is dead, but may not have been collected yet.
        self.assertFalse(is_running(int(pid.group(1))))

    def test_which_versions_can_run_them(self):
        for version in ((22, 18, 0), (22, 99, 1), (23, 6, 0), (24, 0, 0), (100, 0, 0)):
            self.assertTrue(runs_typescript(version), version)
        for version in ((18, 20, 0), (22, 17, 9), (23, 5, 0)):
            self.assertFalse(runs_typescript(version), version)


class ReferenceTest(unittest.TestCase):
    def test_the_tests_of_the_python_version(self):
        """Those that need nothing but the server, against this one. A skipped one would prove nothing."""
        node, version = find_node()
        if node is None:
            self.skipTest(version)
        env = {name: value for name, value in os.environ.items() if name not in NOT_FOR_NODE}
        env["PAIHUO_TEST_SERVER"] = shlex.join([node, os.path.join(TS, "src", "main.ts")])

        def run(case):
            names = ["tests.%s.test_%s" % (case, name) for name in OUTSIDE[case].split()]
            command = [sys.executable, "-m", "unittest"] + names
            options = {"stdin": subprocess.DEVNULL, "capture_output": True, "text": True, "timeout": LIMIT}
            return len(names), subprocess.run(command, cwd=ROOT, env=env, **options).stderr

        with concurrent.futures.ThreadPoolExecutor(SIDE_BY_SIDE) as pool:
            for case, (count, said) in zip(OUTSIDE, pool.map(run, OUTSIDE)):
                with self.subTest(case):
                    self.assertRegex(said, r"Ran %d tests? in \S+\n\nOK\n$" % count)


class LifecycleTest(unittest.TestCase):
    def test_the_lifecycle_checks_with_cli_targets(self):
        """As tests/conformance/lifecycle --copy ts node ts/src/main.ts, but without ACP agents and plugins."""
        node, version = find_node()
        if node is None:
            self.skipTest(version)
        items = [item for item in checks.CHECKS if item.name not in NOT_YET]
        self.assertGreater(len(items), 10)
        with mock.patch.multiple(checks, **ONLY_CLI), concurrent.futures.ThreadPoolExecutor(SIDE_BY_SIDE) as pool:
            rows = list(pool.map(lambda item: visit(item, [node, "ts/src/main.ts"], [TS]), items))
        self.assertEqual([row for row in rows if row["status"] != "ok"], [])


class VectorsTest(unittest.TestCase):
    def test_the_vectors_are_those_of_this_paihuo(self):
        """Else the two versions would go different ways, and nobody would notice."""
        for name in VECTORS:
            with self.subTest(name):
                path = os.path.join(TESTS, name)
                script = [sys.executable, path + ".py"]
                done = subprocess.run(script, capture_output=True, timeout=120)
                self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
                with open(path + ".json", "rb") as fh:
                    same = fh.read() == done.stdout
                # Not assertEqual(): that would print two times 200 KB.
                self.assertTrue(
                    same,
                    "paihuo.py gives other results than ts/test/%s.json has. Write it again with "
                    "`python3 ts/test/%s.py > ts/test/%s.json` and run the tests in ts/: "
                    "the TypeScript version may need the same change." % (name, name, name),
                )


class InstallerTest(unittest.TestCase):
    def test_install_sh_leaves_the_typescript_version_out(self):
        """It is not finished, and nobody who installs paihuo should get it."""
        home = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-ts-install-"))
        self.addCleanup(shutil.rmtree, home, True)
        target = os.path.join(home, "paihuo")
        command = ["bash", os.path.join(ROOT, "install.sh"), "--dir", target, "--bin-dir", os.path.join(home, "bin")]
        command += ["--no-start", "--no-service", "--no-path-edit"]
        env = _isolated_env(home)
        done = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        names = [name for _path, folders, files in os.walk(target) for name in folders + files]
        self.assertIn("paihuo.py", names)
        unwanted = [n for n in names if n == "ts" or n.endswith((".ts", ".mjs")) or n in ("package.json", "vectors.py")]
        self.assertEqual(unwanted, [])


if __name__ == "__main__":
    unittest.main()
