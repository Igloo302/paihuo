"""The TypeScript version in ts/: its own tests, and that it does not drift away from paihuo.py."""

import concurrent.futures
import contextlib
import glob
import io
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
from tests.conformance.lifecycle.checks import CHECKS
from tests.conformance.lifecycle.command import each_check, visit
from tests.harness import ROOT, ServerCase, free_port, is_running
from tests.test_installer import _isolated_env

TS = os.path.join(ROOT, "ts")
TESTS = os.path.join(TS, "test")
# Each is a script that prints what is in the file next to it.
VECTORS = ("vectors", "core_vectors", "http_vectors", "cli_vectors", "acp_vectors", "a2a_vectors", "a2a_server_vectors", "node_vectors", "plugin_vectors", "island_vectors")
LIMIT = 240  # Seconds for one process with tests. The slowest takes less than a minute.
TEST_LIMIT = 200  # For one test. The slowest takes 15 seconds, and a minute on slow processors.
SIDE_BY_SIDE = 3  # Most of the time they wait.
# Those files of ts/test that take longest. The first ones ask paihuo.py the same, side by side. So does
# side-island, but the job for them has no time left.
WITH_BOTH = ("side-together", "side-nodes", "side-a2a-server", "side-a2a", "side-acp", "side-plugins", "side-batches", "side", "side-cli")
WITH_SERVERS = ("side-island", "check", "cli-rough", "conformance")
# Of the others, each of these has a process of its own: they wait long, or measure how long this process works. The
# longest come first. All that are not named here share one, for most of a short test is the start of Node.
ALONE = ("process", "node-sessions", "acp", "acp-reopen", "listen", "http-client", "cli", "acp-agent", "node-tasks", "batch", "command", "main", "lock")
ALONE += ("transcript", "clock", "cli-loud", "a2a", "client-tasks", "pack", "a2a-agent", "island", "island-program")
TOGETHER = 600  # At least so many tests are in the files that share a process.
# Tests of the Python version that this one passes too, see tests/outside.py. Each step makes the list longer.
# Left out are those that try no server, those that start paihuo.py all the same, and those that some systems skip.
# Of what ts/test compares with paihuo.py itself (requests, prompts, outcomes, spellings of folders) there are only a few.
# Of test_nodes*, test_dispatch_matrix and test_show all are here that take less than two seconds, and some longer ones.
OUTSIDE = {
    "test_a2a_client.RequestTest": """
        nothing_about_this_machine_goes_out""",
    "test_a2a_client.TokenTest": """
        the_token_appears_nowhere without_the_token_nothing_is_sent""",
    "test_a2a_client_sessions.RoundTripTest": """
        a_stop_reaches_the_agent from_mcp_to_a2a""",
    "test_a2a_client_sessions.SendTest": """
        a_question_waits_in_pending_until_it_is_answered an_answer_that_comes_too_late_is_not_sent_elsewhere""",
    "test_a2a_client_sessions.ShownTest": """
        a_run_with_every_kind_of_target the_time_of_a_turn_starts_after_the_card""",
    "test_a2a_protocol.EnvelopeTest": """
        a_refusal_reaches_a_client_that_is_still_sending""",
    "test_a2a_tasks.FormatTest": """
        a_request_as_hermes_sends_it a_request_as_openclaw_sends_it""",
    "test_a2a_tasks.SlotTest": """
        finished_a2a_sessions_make_room""",
    "test_acp_only.AcpOnlyTest": """
        sessions_and_pending_work_without_island targets_lists_acp_without_island""",
    "test_acp_reopen.AcpRestartTest": """
        a_conversation_goes_on_after_a_restart_and_a_crash""",
    "test_acp_reopen.RefusalTest": """
        the_config_as_it_is_now_counts the_folder_is_checked_again what_the_agent_says""",
    "test_acp_reopen.TurnTest": """
        a_program_that_the_agent_leaves_behind it_goes_on_after_every_end_but_archive""",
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
        a_label_with_tasks_in_line without_a_word_the_service_goes_on""",
    "test_cli_tasks.IslandTaskTest": """
        a_question_of_island_is_named_while_it_waits""",
    "test_cli_tasks.ListTest": """
        no_targets sessions targets the_time_is_that_of_this_computer""",
    "test_cli_tasks.PluginTaskTest": """
        among_other_targets our_default_folder_is_not_reported_as_unused""",
    "test_cli_tasks.RemoteTaskTest": """
        a_question_is_not_the_end""",
    "test_cli_tasks.RunTest": """
        a_finished_acp_session_does_not_keep_its_slot a_folder_that_is_not_allowed a_task_that_has_not_begun failed_tasks
        no_conclusion no_wait_and_no_start no_wait_for_a_free_slot one_target_prints_only_its_conclusion several_targets
        the_folder_of_a_task the_folder_we_stand_in_is_gone""",
    "test_cli_tasks.ShowTest": """
        a_line_that_is_too_long a_reader_that_leaves a_task_that_goes_on failed_and_unknown""",
    "test_cli_tasks.WaitTest": """
        send what_nobody_knows what_was_given""",
    "test_cli_tasks.WordsTest": """
        a_target_with_an_unusual_name a_text_that_is_an_option a_text_that_is_too_long a_text_without_quotes_starts_nothing help
        options_may_stand_anywhere the_text_from_standard_input""",
    "test_details.AcpDetailsTest": """
        an_agent_that_exits_after_its_turn each_turn_has_its_own_time the_exit_code_of_an_agent_that_ends_by_itself""",
    "test_details.CliDetailsTest": """
        a_timeout_keeps_the_exit_code_of_the_process the_time_and_the_exit_code_of_a_command the_time_so_far_while_it_runs""",
    "test_details.EveryTargetTest": """
        show_keeps_the_numbers_out_of_the_content""",
    "test_dispatch_matrix.MatrixTest": """
        a2a_gives_to_acp a2a_gives_to_cli a2a_gives_to_node a2a_gives_to_plugin a2a_to_a2a a2a_to_acp a2a_to_cli
        a2a_to_node a2a_to_plugin a_loop_ends_when_no_place_is_left_and_leaves_none_taken
        a_loop_over_two_machines_ends_too a_node_passes_no_request_on_to_another_node acp_gives_to_a2a acp_gives_to_acp
        acp_gives_to_cli acp_gives_to_node acp_gives_to_plugin an_a2a_target_of_a_node_is_a_way_around_that
        cli_gives_to_a2a cli_gives_to_acp cli_gives_to_cli cli_gives_to_node cli_gives_to_plugin http_to_acp http_to_cli
        http_to_node http_to_plugin many_at_once_do_not_mix_up_their_answers mcp_to_a2a mcp_to_acp mcp_to_cli
        mcp_to_node mcp_to_plugin node_gives_to_a2a node_gives_to_acp node_gives_to_cli node_gives_to_node
        node_gives_to_plugin plugin_gives_to_a2a plugin_gives_to_acp plugin_gives_to_cli plugin_gives_to_node
        plugin_gives_to_plugin trouble_with_one_harms_no_other""",
    "test_fanout.FanoutTest": """
        async_batch_and_wait_via_http_and_mcp backpressure_and_acp_batch_yield batch_start_failure_and_timeout_isolation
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
    "test_lifecycle.LifecycleTest": """
        a_session_whose_agent_exits_gives_its_slot_back concurrent_starts_respect_the_limit
        failed_starts_give_their_slot_back_and_say_why stop_also_ends_children_that_ignore_sigterm""",
    "test_limits.TimeoutTest": """
        a_cli_target_can_have_a_shorter_limit a_long_limit_does_not_keep_a_stopped_job
        a_short_limit_also_covers_a_blocked_write an_entry_with_a_bad_timeout_is_skipped""",
    "test_mcp.McpQuestionTest": """
        a_question_is_seen_and_answered stop_withdraws_a_question""",
    "test_mcp.McpTest": """
        a_body_may_come_in_chunks initialize_ping_and_tools_list notifications_and_batches""",
    "test_mcp_routes.RouteTest": """
        every_route_has_a_tool without_island""",
    "test_nodes.HopTest": """
        a_node_that_is_this_machine a_request_from_another_machine_stays_here
        the_header_opens_nothing_and_closes_nothing_else two_machines_that_know_each_other""",
    "test_nodes.IslandTest": """
        island_is_asked_only_for_its_own_sessions the_rows_of_island_come_first what_paihuo_starts_does_not_get_the_key""",
    "test_nodes.ListTest": """
        all_nodes_are_asked_at_the_same_time health_counts_the_nodes_and_asks_none pending sessions targets""",
    "test_nodes.RunTest": """
        a_node_that_is_away_for_a_moment a_session_that_the_node_no_longer_knows an_archived_session_is_not_missing""",
    "test_nodes.SessionTest": """
        a_conversation a_task_from_start_to_archive an_unknown_sid_on_a_node mcp show_gives_what_the_node_shows
        stop_ends_the_task_on_the_node the_a2a_server_offers_no_target_of_a_node the_beginning_of_a_sid_is_enough
        the_dispatch_is_in_our_registry the_files_of_a_plugin_are_paths_on_the_node the_folder_is_a_path_on_the_node
        the_node_does_not_hear_of_the_run the_options_are_checked_on_the_node""",
    "test_nodes_errors.ConfigTest": """
        a_broken_file_is_like_an_empty_one a_literal_key_is_refused_without_showing_it
        a_name_never_has_a_space_or_a_line_break plain_http_to_another_machine the_files_of_the_repository
        where_the_key_comes_from which_entries_are_used without_the_key_nothing_is_sent""",
    "test_nodes_errors.ErrorTest": """
        a_chunk_with_a_negative_size a_node_that_is_offline a_node_that_sends_our_key_back
        a_slow_node_next_to_a_fast_one a_start_with_a_strange_sid a_status_that_no_paihuo_gives
        answers_that_are_passed_on answers_that_cannot_be_used lists_that_make_no_sense
        no_answer_after_the_task_went_out""",
    "test_nodes_errors.MachineTest": """
        a_wrong_key old_sessions_are_forgotten_here_only the_answer_to_a_start_gets_lost the_mac_restarts
        the_node_restarts_during_a_wait""",
    "test_nodes_errors.RequestTest": """
        a_name_that_is_no_node a_sid_arrives_as_the_node_calls_it a_start_that_gave_no_session the_run_is_checked_here
        the_task_goes_out_as_it_is what_the_other_routes_send""",
    "test_nodes_errors.WaitTest": """
        a_node_that_is_away_for_a_moment the_end_is_reported_at_once""",
    "test_nodes_errors.WithoutNodesTest": """
        the_answers_are_the_same_as_before the_file_is_created_like_the_others""",
    "test_plugin_check.DocsTest": """
        every_message_of_the_session_is_the_real_one""",
    "test_plugin_check.ExampleTest": """
        it_uses_the_model_and_remembers_its_turns""",
    "test_restart.RestartTest": """
        a_half_written_result_is_not_a_result_after_a_crash a_signal_ends_the_agents_and_paihuo_exits_cleanly
        it_goes_on_although_stderr_takes_no_more_lines the_time_and_the_exit_code_survive_a_restart""",
    "test_sessions.ResultTest": """
        a_command a_command_that_is_ended an_agent lines_written_after_the_end_do_not_change_it""",
    "test_show.ShowTest": """
        clipped_island_output_is_flagged emoji_split_across_chunks_is_joined limit_and_offset_page_through_a_long_reply
        limit_zero_returns_no_items lone_surrogate_does_not_hang_the_turn lone_surrogate_in_a_request_is_accepted
        long_island_show_stays_valid_json long_reply_stays_valid_json_and_keeps_the_newest_lines
        one_very_long_line_is_shortened_not_broken result_is_not_carried_over_from_an_earlier_turn""",
    "test_webhook_plugin.TaskTest": """
        a_failure a_task check_plugin no_secret_is_left_on_the_disk readonly_posts_nothing the_last_line_as_conclusion""",
}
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


OLD_PYTHON = sys.version_info < (3, 10)
SHARED = "the other job for macOS runs them: all of them would take longer than a job may"


def runs_here(with_old_python, platform=sys.platform, in_ci=bool(os.environ.get("CI")), old_python=OLD_PYTHON):
    """Whether this job runs a long class. The Macs of GitHub are slow, so its two jobs there share them.

    The one with the old Python takes half as long again for the same, so it has only one of them.
    Everywhere else, also in both jobs for Linux, all of them run.
    """
    return platform != "darwin" or not in_ci or with_old_python == old_python


def find_node(oldest=OLD_PYTHON):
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


def skipped_in(said):
    """The lines about skipped tests, with the reasons. Some versions of Node write TAP, the others their own form."""
    return [line.strip() for line in re.findall(r"^ *(?:ok \d+ - .* # SKIP|\ufe63 .* # ).*$", said, re.M)]


def run_files(node, paths, env, fewest=1):
    """None if all tests of these files pass, and at least `fewest` have run. Else what they have said.

    CI hears which ones were skipped.
    """
    # A test that hangs ends by itself first, and so it can still clean up.
    command = [node, "--test", "--test-timeout=%d" % (TEST_LIMIT * 1000)]
    # They run in this process, one after the other. Else there would be one more for each file.
    command += ["--experimental-test-isolation=none"] + paths
    options = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.STDOUT}
    with subprocess.Popen(command, cwd=TS, env=env, start_new_session=True, **options) as proc:
        late = ""
        try:
            said = proc.communicate(timeout=LIMIT)[0]
        except subprocess.TimeoutExpired:
            if os.name == "nt":
                import paihuo_platform as pos

                pos.taskkill_tree(proc.pid)
            else:
                os.killpg(proc.pid, signal.SIGKILL)  # With what the tests have started.
            said = proc.communicate()[0]
            late = "no end after %g seconds\n" % LIMIT
    said = said.decode("utf-8", "replace")
    if proc.returncode == 0 and not late:
        # A test that ends the process ends it for all files, and nothing else would tell of it.
        found = re.findall(r"^(?:\x1b\[\d+m)?[#\u2139] tests (\d+)", said, re.M)
        ran = int(found[-1]) if found else 0
        if ran >= fewest:
            if os.environ.get("CI"):
                name = os.path.basename(paths[0]) if len(paths) == 1 else "ts/test"
                sys.stderr.write("".join("%s: %s\n" % (name, line) for line in skipped_in(said)))
            return None
        late = "only %d of at least %d tests\n" % (ran, fewest)
    return late + said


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


class ShareTest(unittest.TestCase):
    def test_each_long_class_runs_in_one_job_for_macos_and_everywhere_else(self):
        for kind in (True, False):
            jobs = [runs_here(kind, "darwin", True, old) for old in (True, False)]
            self.assertEqual(sorted(jobs), [False, True])
            for old in (True, False):
                self.assertTrue(runs_here(kind, "linux", True, old))
                self.assertTrue(runs_here(kind, "darwin", False, old))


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


class CachedCase(unittest.TestCase):
    LONG = True  # tests/side_by_side.py begins with these.

    def setUp(self):
        """Node keeps what it has compiled, so all starts but the first take a quarter of the time."""
        cache = tempfile.mkdtemp(prefix="paihuo-ts-cache-")
        self.addCleanup(shutil.rmtree, cache, True)
        patch = mock.patch.dict(os.environ, NODE_COMPILE_CACHE=cache)
        patch.start()
        self.addCleanup(patch.stop)


class NodeCase(CachedCase):
    def run_tests(self, names):
        """Runs these files of ts/test, or all but WITH_BOTH and WITH_SERVERS. Returns how many there are."""
        node, version = find_node()
        if node is None:
            self.skipTest(version)
        if os.environ.get("CI"):
            sys.stderr.write("Node %d.%d.%d: %s\n" % (version + (node,)))  # stdout is not shown.
        env = {name: value for name, value in os.environ.items() if name not in NOT_FOR_NODE}
        env["PYTHON"] = sys.executable

        paths = sorted(glob.glob(os.path.join(glob.escape(TESTS), "*.test.ts")))
        known = {os.path.basename(path)[: -len(".test.ts")]: path for path in paths}
        groups = [[name] for name in names or ALONE]
        if not names:
            groups.insert(0, [name for name in known if name not in ALONE + WITH_BOTH + WITH_SERVERS])
        with concurrent.futures.ThreadPoolExecutor(SIDE_BY_SIDE) as pool:
            fewest = [1 if len(group) == 1 else TOGETHER for group in groups]
            jobs = [pool.submit(run_files, node, [known[name] for name in group], env, n) for group, n in zip(groups, fewest)]
            for group, job in zip(groups, jobs):
                with self.subTest(", ".join(group)):
                    said = job.result()
                    self.assertIsNone(said, said)
        return sum(map(len, groups))


# This class and the next four take a minute or two each. They are five so that they run side by side:
# tests/side_by_side.py has a time limit for each class.
@unittest.skipUnless(runs_here(with_old_python=True), SHARED)
class BothNodeTest(NodeCase):
    def test_the_tests_with_both_versions(self):
        self.assertEqual(self.run_tests(WITH_BOTH), len(WITH_BOTH))


@unittest.skipUnless(runs_here(with_old_python=False), SHARED)
class ServerNodeTest(NodeCase):
    def test_the_tests_with_whole_servers(self):
        self.assertEqual(self.run_tests(WITH_SERVERS), len(WITH_SERVERS))


class NodeTest(NodeCase):
    def test_all_other_tests_of_the_typescript_version(self):
        everything = len(glob.glob(os.path.join(glob.escape(TESTS), "*.test.ts")))
        self.assertEqual(self.run_tests(None), everything - len(WITH_BOTH + WITH_SERVERS))
        self.assertGreaterEqual(everything, 40)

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
            return run_files(node, [path], dict(os.environ))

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

    def test_ci_says_what_is_skipped(self):
        """Else a file of which nothing runs there would look like one that passes."""
        node, version = find_node()
        if node is None:
            self.skipTest(version)
        folder = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-ts-node-"))
        self.addCleanup(shutil.rmtree, folder)
        path = os.path.join(folder, "x.test.ts")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('import { describe, test } from "node:test";\ntest("good # 1", () => {});\n')
            fh.write('describe("a group", { skip: "no tool" }, () => { test("x", () => {}); });\n')
            fh.write('describe("half", () => { test("a part", { skip: "no disk" }, () => {}); });\n')
        for ci in ("", "true"):
            with mock.patch.dict(os.environ, CI=ci), contextlib.redirect_stderr(io.StringIO()) as told:
                self.assertIsNone(run_files(node, [path], dict(os.environ)))
            lines = told.getvalue().splitlines()
            self.assertEqual(len(lines), 2 if ci else 0, lines)
            for line, words in zip(lines, (("a group", "no tool"), ("a part", "no disk"))):
                self.assertTrue(line.startswith("x.test.ts: ") and all(word in line for word in words), line)
        # Node 22 writes TAP if its output is no terminal.
        tap = "ok 1 - good \\# 1\n    ok 1 - a part # SKIP no disk\nok 2 - half\nok 3 - later # TODO x\n# skipped 1\n"
        self.assertEqual(skipped_in(tap), ["ok 1 - a part # SKIP no disk"])

    def test_tests_that_do_not_run_are_seen(self):
        node, version = find_node()
        if node is None:
            self.skipTest(version)
        folder = os.path.realpath(tempfile.mkdtemp(prefix="paihuo-ts-node-"))
        self.addCleanup(shutil.rmtree, folder)

        def said(fewest, *scripts):
            paths = [os.path.join(folder, "%d.test.ts" % number) for number in range(len(scripts))]
            for path, script in zip(paths, scripts):
                with open(path, "w", encoding="utf-8") as fh:
                    fh.write('import { test } from "node:test";\n' + script)
            return run_files(node, paths, dict(os.environ), fewest)

        two = 'test("a", () => {}); test("b", () => {});'
        self.assertIsNone(said(4, two, two))
        self.assertIn("only 1 of at least 4 tests", said(4, two, two.replace("test(", "test.only(", 1)))
        self.assertIn("only 0 of at least 1 tests", said(1, 'test("a", () => process.exit(0));', two))

    def test_no_test_is_marked_as_the_only_one(self):
        """Without a process for each file Node leaves out all others then, and that is a success."""
        marked = []
        for path in glob.glob(os.path.join(glob.escape(TESTS), "*.ts")):
            with open(path, encoding="utf-8") as fh:
                marked += re.findall(r".*(?:\.only\b|\bonly:).*", fh.read())
        self.assertEqual(marked, [])

    def test_which_versions_can_run_them(self):
        for version in ((22, 18, 0), (22, 99, 1), (23, 6, 0), (24, 0, 0), (100, 0, 0)):
            self.assertTrue(runs_typescript(version), version)
        for version in ((18, 20, 0), (22, 17, 9), (23, 5, 0)):
            self.assertFalse(runs_typescript(version), version)


@unittest.skipUnless(runs_here(with_old_python=False), SHARED)
class ReferenceTest(CachedCase):
    def test_the_tests_of_the_python_version(self):
        """Those that need nothing but the server, against this one. A skipped one would prove nothing."""
        node, version = find_node()
        if node is None:
            self.skipTest(version)
        env = {name: value for name, value in os.environ.items() if name not in NOT_FOR_NODE}
        server = [node, "--import", os.path.join(ROOT, outside.NO_PROGRAMS), os.path.join(TS, "src", "main.ts")]
        env["PAIHUO_TEST_SERVER"] = shlex.join(server)

        def run(names):
            command = [sys.executable, "-m", "unittest"] + names
            options = {"stdin": subprocess.DEVNULL, "capture_output": True, "text": True, "timeout": LIMIT}
            return subprocess.run(command, cwd=ROOT, env=env, **options).stderr

        modules = {}  # Those of a file share a process: its start takes as long as a test.
        for case, names in OUTSIDE.items():
            wanted = modules.setdefault(case.partition(".")[0], [])
            wanted += ["tests.%s.test_%s" % (case, name) for name in names.split()]
        with concurrent.futures.ThreadPoolExecutor(SIDE_BY_SIDE) as pool:
            for module, said in zip(modules, pool.map(run, modules.values())):
                with self.subTest(module):
                    self.assertRegex(said, r"Ran %d tests? in \S+\n\nOK\n$" % len(modules[module]))


@unittest.skipUnless(runs_here(with_old_python=False), SHARED)
class LifecycleTest(CachedCase):
    def test_the_lifecycle_checks(self):
        """As tests/conformance/lifecycle --copy ts node ts/src/main.ts."""
        node, version = find_node()
        if node is None:
            self.skipTest(version)
        self.assertGreater(len(CHECKS), 10)
        rows = list(each_check(lambda item: visit(item, [node, "ts/src/main.ts"], [TS]), SIDE_BY_SIDE))
        self.assertEqual(len(rows), len(CHECKS))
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
