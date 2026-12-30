"""Lightweight parallel dispatch (fan-out / fan-in) on start and wait."""

import json
import os
import sys
import threading
import time
import unittest
from urllib.parse import urlencode

from tests.harness import ServerCase
from tests.test_mcp import McpCalls
from tests.test_nodes import NodeCase, until


class FanoutTest(McpCalls, ServerCase):
    def add_cli(self, name, code, extract="last-line", timeout=None, **more):
        path = os.path.join(self.dir, "cli-targets.json")
        with open(path, encoding="utf-8") as fh:
            entries = json.load(fh)
        entries = [e for e in entries if e["name"] != name]
        entry = {
            "name": name,
            "cmd": sys.executable,
            "args": ["-c", code, "{prompt}"],
            "extract": extract,
        }
        if timeout is not None:
            entry["timeout"] = timeout
        entries.append(dict(entry, **more))
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(entries, fh)

    def test_multi_sid_http_and_mcp_mixed_targets(self):
        s_acp = self.start("acp:ok", text="alpha")
        s_cli = self.start("cli:echo", text="beta")
        # Wait with comma-separated ?sids=
        status, payload = self.call("GET", "/wait?sids=%s,%s&timeout=15" % (s_acp, s_cli))
        self.assertEqual(status, 200, payload)
        self.assertFalse(payload["timed_out"])
        self.assertEqual(
            payload["counts"],
            {"total": 2, "ok": 2, "failed": 0, "timed_out": 0, "running": 0, "queued": 0},
        )
        self.assertEqual([r["sid"] for r in payload["sessions"]], [s_acp, s_cli])
        self.assertEqual([r["status"] for r in payload["sessions"]], ["ok", "ok"])
        self.assertIn("2/2 ok", payload["summary"])
        self.assertIn("acp:ok", payload["summary"])
        self.assertIn("cli:echo", payload["summary"])
        self.assertEqual(payload["sessions"][1]["result"], "answer to beta")

        # Repeated ?sid=a&sid=b yields identical fan-in contract
        status2, payload2 = self.call(
            "GET", "/wait?sid=%s&sid=%s&timeout=15" % (s_cli, s_acp)
        )
        self.assertEqual(status2, 200, payload2)
        self.assertEqual([r["sid"] for r in payload2["sessions"]], [s_cli, s_acp])
        self.assertEqual(payload2["counts"]["ok"], 2)

        # MCP wait(sids=[...])
        mcp_out = self.tool_ok("wait", {"sids": [s_acp, s_cli], "timeout": 15})
        self.assertFalse(mcp_out["timed_out"])
        self.assertEqual(mcp_out["counts"]["ok"], 2)
        self.assertIn("2/2 ok", mcp_out["summary"])

    def test_multi_sid_failure_isolation(self):
        self.add_cli(
            "softfail",
            "print('RESULT: FAIL missing fixture')",
        )
        s_ok = self.start("cli:echo", text="healthy")
        s_fail = self.start("cli:fail", text="boom")
        s_soft = self.start("cli:softfail", text="soft")
        self.mod.record_dispatch("acp-amb1", "acp:mock", None, {"kind": "acp"})
        self.mod.record_dispatch("acp-amb2", "acp:mock", None, {"kind": "acp"})

        sids = [s_ok, s_fail, s_soft, "acp-zzzz", "acp-amb"]
        status, payload = self.call(
            "GET", "/wait?sids=%s&timeout=15" % ",".join(sids)
        )
        self.assertEqual(status, 200, payload)
        self.assertFalse(payload["timed_out"])
        self.assertEqual(payload["counts"]["total"], 5)
        self.assertEqual(payload["counts"]["ok"], 1)
        self.assertEqual(payload["counts"]["failed"], 4)
        by_sid = {r["sid"]: r for r in payload["sessions"]}
        self.assertEqual(by_sid[s_ok]["status"], "ok")
        self.assertEqual(by_sid[s_ok]["result"], "answer to healthy")
        self.assertEqual(by_sid[s_fail]["status"], "failed")
        self.assertEqual(by_sid[s_soft]["status"], "failed")
        self.assertIn("FAIL missing fixture", by_sid[s_soft]["result"])
        self.assertEqual(by_sid["acp-zzzz"]["activity"], "missing")
        self.assertEqual(by_sid["acp-zzzz"]["status"], "failed")
        self.assertEqual(by_sid["acp-amb"]["error"], "ambiguous sid")
        self.assertEqual(by_sid["acp-amb"]["status"], "failed")
        self.assertIn("1/5 ok, 4 failed", payload["summary"])

    def test_multi_sid_wait_window_timeout_returns_completed_results(self):
        s_ok = self.start("cli:echo", text="fast-done")
        s_slow = self.start("cli:sleep", text="slow")
        self.wait(s_ok, timeout=10)
        status, payload = self.call(
            "GET", "/wait?sids=%s,%s&timeout=1" % (s_ok, s_slow)
        )
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["timed_out"])
        by_sid = {r["sid"]: r for r in payload["sessions"]}
        self.assertEqual(by_sid[s_ok]["status"], "ok")
        self.assertEqual(by_sid[s_ok]["result"], "answer to fast-done")
        self.assertEqual(by_sid[s_slow]["status"], "running")
        self.assertEqual(payload["counts"]["ok"], 1)
        self.assertEqual(payload["counts"]["running"], 1)
        self.assertIn("1/2 ok, 1 running", payload["summary"])
        self.assertIn("answer to fast-done", payload["summary"])
        self.call("POST", "/stop", {"sid": s_slow})

    def test_multi_sid_isolates_island_failure(self):
        self.fake_island("sys.exit('island closed')\n")
        s_ok = self.start("cli:echo", text="local-still-works")
        status, payload = self.call(
            "GET", "/wait?sids=isl-000001,%s&timeout=2" % s_ok
        )
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["timed_out"])  # The session may go on.
        by_sid = {r["sid"]: r for r in payload["sessions"]}
        self.assertEqual(by_sid["isl-000001"]["status"], "failed")
        self.assertTrue(by_sid["isl-000001"].get("error"))
        self.assertEqual(by_sid[s_ok]["status"], "ok")
        self.assertEqual(by_sid[s_ok]["result"], "answer to local-still-works")

    def test_multi_sid_prunes_finished_island_session(self):
        calls = []

        def fake_island_sessions(_since):
            calls.append(1)
            row = {"sid": "isl-000001", "activity": "done"}
            return 0, json.dumps({"sessions": [row]}), "", False

        self.mod.island_sessions = fake_island_sessions
        self.mod.run_island = lambda *_args, **_options: (0, '{"items": []}', "", False)
        self.mod.WAIT_POLL_SEC = 0.2
        s_slow = self.start("cli:sleep", text="slow")
        status, payload = self.call(
            "GET", "/wait?sids=isl-000001,%s&timeout=1" % s_slow
        )
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["timed_out"])
        self.assertEqual(len(calls), 1, calls)
        by_sid = {r["sid"]: r for r in payload["sessions"]}
        self.assertEqual(by_sid["isl-000001"]["status"], "ok")
        self.assertEqual(by_sid[s_slow]["status"], "running")
        self.call("POST", "/stop", {"sid": s_slow})

    def test_legacy_run_unchanged_and_summary_opt_in(self):
        sid = self.start("cli:echo", text="legacy", run="legacy-run")
        status, legacy = self.call("GET", "/wait?run=legacy-run&timeout=10")
        self.assertEqual(status, 200, legacy)
        self.assertEqual(sorted(legacy), ["run", "sessions", "timed_out"])
        self.assertNotIn("status", legacy["sessions"][0])
        self.assertNotIn("result", legacy["sessions"][0])

        status, with_sum = self.call(
            "GET", "/wait?run=legacy-run&summary=true&timeout=10"
        )
        self.assertEqual(status, 200, with_sum)
        self.assertEqual(with_sum["run"], "legacy-run")
        self.assertEqual(with_sum["counts"]["ok"], 1)
        self.assertEqual(with_sum["sessions"][0]["sid"], sid)
        self.assertEqual(with_sum["sessions"][0]["result"], "answer to legacy")
        self.assertIn("1/1 ok", with_sum["summary"])

        mcp_sum = self.tool_ok(
            "wait", {"run": "legacy-run", "summary": True, "timeout": 10}
        )
        self.assertEqual(mcp_sum["counts"]["ok"], 1)
        self.assertIn("1/1 ok", mcp_sum["summary"])

    def test_async_batch_and_wait_via_http_and_mcp(self):
        status, started = self.call(
            "POST",
            "/start",
            {
                "tasks": [
                    {"id": "a", "target": "cli:echo", "text": "one"},
                    {"target": "acp:ok", "text": "two"},
                ]
            },
        )
        self.assertEqual(status, 200, started)
        self.assertTrue(started["run"].startswith("run-"))
        self.assertEqual(started["max_concurrent"], 4)
        self.assertEqual([t["id"] for t in started["tasks"]], ["a", "t1"])

        status, waited = self.call(
            "GET", "/wait?run=%s&timeout=20" % started["run"]
        )
        self.assertEqual(status, 200, waited)
        self.assertFalse(waited["timed_out"])
        self.assertEqual(waited["counts"]["ok"], 2)
        self.assertEqual([r["id"] for r in waited["sessions"]], ["a", "t1"])
        self.assertIn("2/2 ok", waited["summary"])
        self.assertIn("a (cli:echo)", waited["summary"])
        self.assertIn("t1 (acp:ok)", waited["summary"])

        # MCP async batch + wait
        mcp_started = self.tool_ok(
            "start",
            {"tasks": [{"target": "cli:echo", "text": "mcp-one"}]},
        )
        mcp_waited = self.tool_ok(
            "wait", {"run": mcp_started["run"], "timeout": 20}
        )
        self.assertEqual(mcp_waited["counts"]["ok"], 1)
        self.assertEqual(mcp_waited["sessions"][0]["result"], "answer to mcp-one")

    def test_oneshot_batch_wait_defaults_and_resume(self):
        # HTTP one-shot wait=true
        status, done = self.call(
            "POST",
            "/start",
            {
                "run": "oneshot-http",
                "wait": True,
                "timeout": 20,
                "tasks": [
                    {"id": "x", "target": "cli:echo", "text": "hi"},
                    {"id": "y", "target": "acp:ok", "text": "hi"},
                ],
            },
        )
        self.assertEqual(status, 200, done)
        self.assertFalse(done["timed_out"])
        self.assertEqual(done["counts"]["ok"], 2)

        # Verify MCP wait default (45) vs HTTP wait default (120)
        captured = []
        orig_batch_wait = self.mod.BatchRun.wait

        def spy_wait(batch_self, timeout_s, summary=True):
            captured.append(timeout_s)
            return orig_batch_wait(batch_self, timeout_s, summary=summary)

        self.mod.BatchRun.wait = spy_wait
        try:
            self.call(
                "POST",
                "/start",
                {"wait": True, "tasks": [{"target": "cli:echo", "text": "h"}]},
            )
            self.tool_ok(
                "start",
                {"wait": True, "tasks": [{"target": "cli:echo", "text": "m"}]},
            )
        finally:
            self.mod.BatchRun.wait = orig_batch_wait
        self.assertEqual(captured, [120, 45])

        # Partial timeout then resume with wait(run=...)
        self.add_cli(
            "brief",
            "import sys, time; time.sleep(1.8); print('RESULT: brief ' + sys.argv[1])",
        )
        status, partial = self.call(
            "POST",
            "/start",
            {
                "run": "resume-me",
                "wait": True,
                "timeout": 1,
                "tasks": [
                    {"id": "fast", "target": "cli:echo", "text": "now"},
                    {"id": "slow", "target": "cli:brief", "text": "later"},
                ],
            },
        )
        self.assertEqual(status, 200, partial)
        self.assertTrue(partial["timed_out"])
        by_id = {r["id"]: r for r in partial["sessions"]}
        self.assertEqual(by_id["fast"]["status"], "ok")
        self.assertEqual(by_id["fast"]["result"], "answer to now")
        self.assertIn(by_id["slow"]["status"], ("running", "queued"))

        status, finished = self.call("GET", "/wait?run=resume-me&timeout=15")
        self.assertEqual(status, 200, finished)
        self.assertFalse(finished["timed_out"])
        self.assertEqual(finished["counts"]["ok"], 2)
        self.assertEqual(finished["sessions"][1]["result"], "brief later")

    def test_concurrency_cap_enforced(self):
        counter_file = os.path.join(self.dir, "active.count")
        peak_file = os.path.join(self.dir, "peak.count")
        script_path = os.path.join(self.dir, "capped.py")
        with open(script_path, "w", encoding="utf-8") as fh:
            fh.write(
                "import fcntl, os, sys, time\n"
                "cf, pf = %r, %r\n"
                "lockf = cf + '.lock'\n"
                "def bump(delta):\n"
                "    with open(lockf, 'a+', encoding='utf-8') as lf:\n"
                "        fcntl.flock(lf, fcntl.LOCK_EX)\n"
                "        if os.path.exists(cf):\n"
                "            with open(cf, encoding='utf-8') as r:\n"
                "                cur = int(r.read())\n"
                "        else:\n"
                "            cur = 0\n"
                "        cur += delta\n"
                "        with open(cf, 'w', encoding='utf-8') as w:\n"
                "            w.write(str(cur))\n"
                "        if os.path.exists(pf):\n"
                "            with open(pf, encoding='utf-8') as r:\n"
                "                peak = int(r.read())\n"
                "        else:\n"
                "            peak = 0\n"
                "        if cur > peak:\n"
                "            with open(pf, 'w', encoding='utf-8') as w:\n"
                "                w.write(str(cur))\n"
                "bump(1)\n"
                "time.sleep(0.25)\n"
                "bump(-1)\n"
                "print('RESULT: done ' + sys.argv[1])\n"
                % (counter_file, peak_file)
            )
        cli_path = os.path.join(self.dir, "cli-targets.json")
        with open(cli_path, encoding="utf-8") as fh:
            entries = json.load(fh)
        entries.append(
            {
                "name": "capped",
                "cmd": sys.executable,
                "args": [script_path, "{prompt}"],
                "extract": "last-line",
            }
        )
        with open(cli_path, "w", encoding="utf-8") as fh:
            json.dump(entries, fh)
        tasks = [{"id": "t%d" % i, "target": "cli:capped", "text": str(i)} for i in range(6)]
        status, payload = self.call(
            "POST",
            "/start",
            {"max_concurrent": 2, "wait": True, "timeout": 30, "tasks": tasks},
        )
        self.assertEqual(status, 200, payload)
        self.assertFalse(payload["timed_out"])
        self.assertEqual(payload["counts"]["ok"], 6, payload)
        with open(peak_file, encoding="utf-8") as fh:
            peak = int(fh.read().strip())
        self.assertLessEqual(peak, 2)
        self.assertGreaterEqual(peak, 1)

    def test_backpressure_and_acp_batch_yield(self):
        # 6 CLI tasks with max_concurrent=6 (> CLI_MAX_CONCURRENT=4)
        self.add_cli(
            "short",
            "import sys, time; time.sleep(0.15); print('RESULT: cli ' + sys.argv[1])",
        )
        status, cli_res = self.call(
            "POST",
            "/start",
            {
                "max_concurrent": 6,
                "wait": True,
                "timeout": 30,
                "tasks": [{"target": "cli:short", "text": str(i)} for i in range(6)],
            },
        )
        self.assertEqual(status, 200, cli_res)
        self.assertFalse(cli_res["timed_out"])
        self.assertEqual(cli_res["counts"]["ok"], 6, cli_res)

        # 6 ACP tasks with max_concurrent=2 (> ACP_MAX_CONCURRENT=4 total)
        status, acp_res = self.call(
            "POST",
            "/start",
            {
                "max_concurrent": 2,
                "wait": True,
                "timeout": 40,
                "tasks": [{"target": "acp:ok", "text": str(i)} for i in range(6)],
            },
        )
        self.assertEqual(status, 200, acp_res)
        self.assertFalse(acp_res["timed_out"])
        self.assertEqual(acp_res["counts"]["ok"], 6, acp_res)

    def test_batch_start_failure_and_timeout_isolation(self):
        self.mod.FOLDER_ROOTS = [self.dir]
        status, payload = self.call(
            "POST",
            "/start",
            {
                "wait": True,
                "timeout": 20,
                "tasks": [
                    {"id": "ok-cli", "target": "cli:echo", "text": "good"},
                    {"id": "bad-target", "target": "cli:nope", "text": "bad"},
                    {
                        "id": "bad-folder",
                        "target": "cli:echo",
                        "text": "denied",
                        "folder": "/tmp",
                    },
                    {"id": "hang-cli", "target": "cli:sleep", "text": "hang", "timeout": 1},
                    {"id": "ok-acp", "target": "acp:ok", "text": "fine"},
                ],
            },
        )
        self.assertEqual(status, 200, payload)
        self.assertFalse(payload["timed_out"])
        self.assertEqual(
            payload["counts"],
            {"total": 5, "ok": 2, "failed": 2, "timed_out": 1, "running": 0, "queued": 0},
            payload,
        )
        by_id = {r["id"]: r for r in payload["sessions"]}
        self.assertEqual(by_id["ok-cli"]["status"], "ok")
        self.assertEqual(by_id["ok-cli"]["result"], "answer to good")
        self.assertEqual(by_id["ok-acp"]["status"], "ok")
        self.assertEqual(by_id["bad-target"]["status"], "failed")
        self.assertEqual(by_id["bad-folder"]["status"], "failed")
        self.assertEqual(by_id["hang-cli"]["status"], "timed_out")
        self.assertEqual(by_id["hang-cli"]["result"], "FAIL task timeout after 1s")
        self.assertEqual(self.mod.CLI_LIVE, {})
        self.assertIn("2/5 ok, 2 failed, 1 timed_out", payload["summary"])

    def test_inherited_defaults_overrides_and_auto_ids(self):
        work = os.path.join(self.dir, "workspace", "subproj")
        os.makedirs(work)
        self.mod.FOLDER_ROOTS = [self.dir]
        status, payload = self.call(
            "POST",
            "/start",
            {
                "text": "default-prompt",
                "folder": work,
                "report": True,
                "task_timeout": 10,
                "wait": True,
                "timeout": 20,
                "tasks": [
                    {"id": "t1", "target": "cli:cwd"},
                    {"target": "cli:echo", "text": "override-prompt"},
                    {"target": "cli:echo", "text": "no-report", "report": False},
                ],
            },
        )
        self.assertEqual(status, 200, payload)
        self.assertEqual([r["id"] for r in payload["sessions"]], ["t1", "t2", "t3"])
        self.assertIn(work, payload["sessions"][0]["result"])
        sid_override = payload["sessions"][1]["sid"]
        markdown = self.show(sid_override)["markdown"]
        self.assertIn("override-prompt", markdown)
        self.assertIn(self.mod.REPORT_SUFFIX, markdown)
        self.assertEqual(payload["sessions"][2]["result"], "answer to no-report")

    def test_summary_capped_at_max_chars(self):
        rows = [
            {
                "id": "branch-%02d" % i,
                "sid": "cli-%02d" % i,
                "target": "cli:echo",
                "status": "ok",
                "result": "x" * 300,
            }
            for i in range(32)
        ]
        counts = self.mod.build_fanin_counts(rows)
        summary = self.mod.format_fanin_summary(rows, counts)
        self.assertLessEqual(len(summary), self.mod.FANOUT_SUMMARY_MAX)
        self.assertIn("32/32 ok", summary)
        self.assertIn("more branches; see sessions", summary)

    def test_validation_and_limits(self):
        # target + tasks mutually exclusive (including empty string)
        for bad_target in ("cli:echo", ""):
            self.assertEqual(
                self.call(
                    "POST",
                    "/start",
                    {
                        "target": bad_target,
                        "tasks": [{"target": "cli:echo", "text": "x"}],
                    },
                )[0],
                400,
                repr(bad_target),
            )
        # Empty tasks
        self.assertEqual(self.call("POST", "/start", {"tasks": []})[0], 400)
        # > FANOUT_MAX_TASKS tasks
        too_many = [{"target": "cli:echo", "text": "x"} for _ in range(33)]
        self.assertEqual(self.call("POST", "/start", {"tasks": too_many})[0], 400)
        # Invalid max_concurrent (out of range, empty string, bool, non-integer)
        for bad in (0, -1, 17, 999, "", True, "abc"):
            self.assertEqual(
                self.call(
                    "POST",
                    "/start",
                    {
                        "max_concurrent": bad,
                        "tasks": [{"target": "cli:echo", "text": "x"}],
                    },
                )[0],
                400,
                repr(bad),
            )
        # Invalid task_timeout and per-task timeout
        for bad in (0, 86401, "", True):
            self.assertEqual(
                self.call(
                    "POST",
                    "/start",
                    {
                        "task_timeout": bad,
                        "tasks": [{"target": "cli:echo", "text": "x"}],
                    },
                )[0],
                400,
                ("task_timeout", repr(bad)),
            )
            self.assertEqual(
                self.call(
                    "POST",
                    "/start",
                    {
                        "tasks": [{"target": "cli:echo", "text": "x", "timeout": bad}],
                    },
                )[0],
                400,
                ("task.timeout", repr(bad)),
            )
        # Duplicate task id
        self.assertEqual(
            self.call(
                "POST",
                "/start",
                {
                    "tasks": [
                        {"id": "dup", "target": "cli:echo", "text": "a"},
                        {"id": "dup", "target": "cli:echo", "text": "b"},
                    ]
                },
            )[0],
            400,
        )
        # Duplicate explicit run (409)
        self.start("cli:echo", text="first", run="taken-run")
        self.assertEqual(
            self.call(
                "POST",
                "/start",
                {
                    "run": "taken-run",
                    "tasks": [{"target": "cli:echo", "text": "b"}],
                },
            )[0],
            409,
        )
        # Conflicting wait selectors and empty sids
        for path in (
            "/wait?sids=",
            "/wait?sids=a,,b",
            "/wait?sids=a&sid=b",
            "/wait?sids=a&run=r",
            "/wait?sid=a&sid=b&run=r",
            "/wait?sid=a&run=r",
            "/wait?sid=a&summary=maybe",
        ):
            self.assertEqual(self.call("GET", path)[0], 400, path)
        is_err, _p = self.tool_json("wait", {"sid": "a", "sids": ["b"]})
        self.assertTrue(is_err)
        is_err, _p = self.tool_json("wait", {"sids": []})
        self.assertTrue(is_err)
        # > 32 duplicate sids still rejected with 400 before deduplication
        dup_sids = ["acp-dup"] * 33
        self.assertEqual(
            self.call("GET", "/wait?sids=" + ",".join(dup_sids))[0], 400
        )
        is_err, _p = self.tool_json("wait", {"sids": dup_sids})
        self.assertTrue(is_err)

        # Active batch limit (429)
        orig_limit = self.mod.FANOUT_MAX_ACTIVE_BATCHES
        self.mod.FANOUT_MAX_ACTIVE_BATCHES = 1
        try:
            s, b1 = self.call(
                "POST",
                "/start",
                {"tasks": [{"target": "cli:sleep", "text": "hold", "timeout": 5}]},
            )
            self.assertEqual(s, 200, b1)
            s2, b2 = self.call(
                "POST",
                "/start",
                {"tasks": [{"target": "cli:echo", "text": "over"}]},
            )
            self.assertEqual((s2, b2["error"]), (429, "fanout concurrency limit"))
            self.mod.cancel_all_batches("test cleanup")
            self.call("GET", "/wait?run=%s&timeout=10" % b1["run"])
        finally:
            self.mod.FANOUT_MAX_ACTIVE_BATCHES = orig_limit

    def test_a_running_island_task_says_that_it_needs_the_user(self):
        self.fake_island("print(json.dumps({'sid': 'isl-000001'}))\n")
        row = {"sid": "isl-000001", "activity": "processing", "attention": "permission"}
        self.mod.island_sessions = lambda _since: (0, json.dumps([row]), "", False)
        body = {"tasks": [{"target": "auto-claude", "text": "x"}]}
        run = self.call("POST", "/start", body)[1]["run"]

        def attention():
            payload = self.call("GET", "/wait?run=%s&timeout=1" % run)[1]
            [found] = payload["sessions"]
            self.assertEqual((found["status"], payload["timed_out"]), ("running", True))
            return found.get("attention")

        self.assertEqual(attention(), "permission")
        row["attention"] = ""  # The user has answered.
        self.assertIsNone(attention())
        row["activity"] = "done"
        payload = self.call("GET", "/wait?run=%s&timeout=5" % run)[1]
        self.assertFalse(payload["timed_out"], payload)

    def test_a_row_is_about_the_first_turn_even_if_the_next_one_was_faster(self):
        """The thread of a batch may be slow: it looks for the first time when somebody has sent a message."""
        gate = os.path.join(self.dir, "gate")
        code = "import os, sys, time\ntext = sys.argv[-1]\n"
        code += "while os.path.isabs(text) and not os.path.exists(text): time.sleep(0.02)\nprint(text)"
        more = {"new": ["--new", "{id}"], "resume": ["--resume", "{id}"]}
        self.add_cli("goes-on", code, args=["-c", code, "{session}", "{prompt}"], **more)
        look, real = threading.Event(), self.mod.BatchRun._wait_local
        self.addCleanup(look.set)

        def late(*args):
            look.wait(60)
            real(*args)

        self.mod.BatchRun._wait_local = late
        body = {"text": "RESULT: first", "tasks": [{"target": "acp:echo"}, {"target": "cli:goes-on"}]}
        run = self.call("POST", "/start", body)[1]["run"]
        tasks = self.mod.get_batch_run(run).tasks
        until(lambda: all(task["sid"] for task in tasks))
        acp, cli = [task["sid"] for task in tasks]
        for sid, text in ((acp, "RESULT: second"), (acp, "RESULT: third"), (cli, gate)):
            self.wait(sid)
            self.assertEqual(self.call("POST", "/send", {"sid": sid, "text": text})[0], 200)
        self.wait(acp)
        look.set()
        payload = self.call("GET", "/wait?timeout=20&run=" + run)[1]
        self.assertFalse(payload["timed_out"], payload)
        rows = payload["sessions"]
        self.assertEqual([row["result"] for row in rows], ["first"] * 2)
        self.assertEqual([row["activity"] for row in rows], ["waiting_for_input", "done"])
        self.assertEqual(rows[1]["process_exit_code"], 0)
        self.assertEqual(self.result(acp)["result"], "third")
        self.assertEqual(self.mod.exec_wait_sid(cli, 0)[1]["activity"], "processing")
        with open(gate, "w"):
            pass

    def test_stop_all_cancels_queued_batch_and_wakes_wait(self):
        status, started = self.call(
            "POST",
            "/start",
            {
                "max_concurrent": 1,
                "tasks": [
                    {"id": "first", "target": "cli:sleep", "text": "one"},
                    {"id": "second", "target": "cli:echo", "text": "two"},
                ],
            },
        )
        self.assertEqual(status, 200, started)
        wait_result = {}

        def waiter():
            wait_result["ans"] = self.mod.exec_wait_batch(started["run"], 20)

        t = threading.Thread(target=waiter, daemon=True)
        t.start()
        time.sleep(0.2)
        self.mod.stop_all("paihuo stopped")
        t.join(timeout=10)
        self.assertFalse(t.is_alive())
        st, payload = wait_result["ans"]
        self.assertEqual(st, 200)
        self.assertFalse(payload["timed_out"])
        self.assertEqual(payload["counts"]["ok"], 0)
        self.assertEqual(payload["counts"]["failed"], 2)
        self.assertIn("paihuo stopped", payload["sessions"][1]["result"])


class FanoutNodeTest(NodeCase):
    def test_multi_sid_across_nodes_and_hop_guard(self):
        gone_stub = self.stub()
        self.mac.nodes(self.node("tokyo", self.tokyo), self.node("gone", gone_stub))
        s_local = self.start("cli:echo", text="here")
        s_remote = self.start("tokyo/cli:echo", text="there")
        s_bad_node = self.start("gone/cli:stub", text="bye")
        self.mac.nodes(self.node("tokyo", self.tokyo))
        query = urlencode({"sids": "%s,%s,%s" % (s_local, s_remote, s_bad_node), "timeout": 15})
        status, payload = self.mac.call("GET", "/wait?" + query)
        self.assertEqual(status, 200, payload)
        self.assertFalse(payload["timed_out"])
        self.assertEqual(payload["counts"]["ok"], 2, payload)
        self.assertEqual(payload["counts"]["failed"], 1, payload)
        by_sid = {r["sid"]: r for r in payload["sessions"]}
        self.assertEqual(by_sid[s_local]["result"], "answer to here")
        self.assertEqual(by_sid[s_remote]["result"], "answer to there")
        self.assertEqual(by_sid[s_bad_node]["status"], "failed")
        self.assertEqual(by_sid[s_bad_node]["error"], "node is gone")

        # Forwarded request (hop=True) refuses second hop with 400
        hop_headers = {
            "Authorization": "Bearer " + self.mac.key,
            "X-Paihuo-Hop": "1",
        }
        status, raw = self.mac.raw(
            "GET", "/wait?" + urlencode({"sids": s_remote, "timeout": 5}), None, hop_headers
        )
        self.assertEqual(status, 400)
        self.assertIn(b"no second hop", raw)

        # Forwarded wait(run=<batch>) containing remote target also returns 400
        status, batch_started = self.mac.call(
            "POST",
            "/start",
            {"tasks": [{"target": "tokyo/cli:echo", "text": "hop-batch"}]},
        )
        self.assertEqual(status, 200, batch_started)
        status, raw = self.mac.raw(
            "GET",
            "/wait?" + urlencode({"run": batch_started["run"], "timeout": 5}),
            None,
            hop_headers,
        )
        self.assertEqual(status, 400)
        self.assertIn(b"no second hop", raw)

    def test_a_running_task_on_a_node_says_that_it_needs_the_user(self):
        stub = self.box()
        waits = {"activity": "processing", "attention": "permission", "timed_out": True}
        stub.script["/wait"] = [waits]
        body = {"tasks": [{"target": "box/cli:stub", "text": "x"}], "wait": True, "timeout": 2}
        status, payload = self.mac.call("POST", "/start", body)
        self.assertEqual((status, payload["timed_out"]), (200, True), payload)
        [row] = payload["sessions"]
        self.assertEqual((row["status"], row.get("attention")), ("running", "permission"))
        stub.script["/wait"] = [None]
        payload = self.mac.call("GET", "/wait?run=%s&timeout=30" % payload["run"])[1]
        self.assertEqual((payload["timed_out"], payload["counts"]["ok"]), (False, 1), payload)


if __name__ == "__main__":
    unittest.main()
