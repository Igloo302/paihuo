"""History and stats from registry rows and log sizes (no real agents)."""

import json
import os
import unittest

from tests.harness import ServerCase, http_json, load_module

import history_stats


_PARSED_MOD = None


def _at_sec(value):
    global _PARSED_MOD
    if _PARSED_MOD is None:
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        _PARSED_MOD = load_module(root)
    return _PARSED_MOD.created_sec(value)


class HistoryStatsLogicTest(unittest.TestCase):
    def test_status_and_compression(self):
        sessions = {
            "cli-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee": {
                "target": "cli:mock",
                "kind": "cli",
                "at": "2026-01-01T12:00:00Z",
                "activity": "done",
                "result": "RESULT: ok",
                "duration_sec": 10.0,
                "process_exit_code": 0,
                "settled": True,
            },
            "cli-bbbbbbbb-cccc-dddd-eeee-ffffffffffff": {
                "target": "cli:mock",
                "kind": "cli",
                "at": "2026-01-01T11:00:00Z",
                "activity": "failed",
                "result": "FAIL nope",
                "duration_sec": 5.0,
                "process_exit_code": 1,
                "settled": True,
            },
        }

        def raw(_sid):
            return 1000

        def conc(_sid, entry):
            text = str(entry.get("result") or "")
            if text.startswith("RESULT:"):
                text = text.split(":", 1)[1].strip()
            return len(text)

        rows = history_stats.collect_rows(
            sessions,
            parse_created=_at_sec,
            raw_chars_for=raw,
            conclusion_chars_for=conc,
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["sid"], "cli-aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
        self.assertEqual(rows[0]["status"], "ok")
        body = history_stats.stats_payload(
            sessions,
            parse_created=_at_sec,
            raw_chars_for=raw,
            conclusion_chars_for=conc,
        )
        self.assertEqual(body["count"], 2)
        self.assertEqual(body["ok"], 1)
        self.assertEqual(body["failed"], 1)
        self.assertEqual(body["success_rate"], 0.5)
        self.assertGreater(body["compression_ratio"], 1)

    def test_plugin_acp_rows_and_node_sessions_omitted(self):
        sessions = {
            "acp-eeeeeeee-1111-2222-3333-444444444444": {
                "target": "echo:one",
                "kind": "acp",
                "plugin": "echo 1.0",
                "at": "2026-01-01T10:00:00Z",
                "activity": "done",
                "result": "RESULT: hi",
                "settled": True,
            },
            "cli-ffffffff-1111-2222-3333-444444444444": {
                "target": "cli:mock",
                "kind": "cli",
                "node": "tokyo",
                "at": "2026-01-01T09:00:00Z",
                "activity": "done",
                "result": "RESULT: remote",
                "settled": True,
            },
            "cli-aaaaaaaa-1111-2222-3333-444444444444": {
                "target": "cli:mock",
                "kind": "cli",
                "at": "2026-01-01T08:00:00Z",
                "activity": "done",
                "result": "RESULT: local",
                "settled": True,
            },
        }
        zero = lambda *_args, **_kw: 0
        rows = history_stats.collect_rows(
            sessions,
            parse_created=_at_sec,
            raw_chars_for=lambda _sid: 0,
            conclusion_chars_for=zero,
        )
        sids = {row["sid"] for row in rows}
        self.assertEqual(
            sids,
            {
                "acp-eeeeeeee-1111-2222-3333-444444444444",
                "cli-aaaaaaaa-1111-2222-3333-444444444444",
            },
        )
        self.assertFalse(history_stats.is_dispatch_entry(sessions["cli-ffffffff-1111-2222-3333-444444444444"]))

    def test_queued_activity_is_running_status(self):
        self.assertEqual(history_stats.status_of("queued", ""), "running")
        self.assertEqual(history_stats.status_of("processing", ""), "running")
        self.assertEqual(history_stats.status_of("done", "RESULT: ok"), "ok")

    def test_missing_activity_is_done_like_sessions(self):
        for missing in (None, ""):
            self.assertEqual(history_stats.status_of(missing, "RESULT: ok"), "ok")

    def test_missing_kind_prefix_dispatch(self):
        self.assertTrue(history_stats.is_dispatch_entry({"target": "cli:no-kind-field"}))
        self.assertTrue(history_stats.is_dispatch_entry({"target": "grokbot:desktop"}))
        self.assertFalse(history_stats.is_dispatch_entry({"target": "grokbot:desktop", "node": "x"}))

    def test_parse_target_filter(self):
        self.assertEqual(history_stats.parse_target_filter("cli:x", given=False), (None, None))
        self.assertEqual(
            history_stats.parse_target_filter("  cli:x  ", given=True),
            ("cli:x", None),
        )
        err = history_stats.parse_target_filter("   ", given=True)[1]
        self.assertIn("non-empty", err)

    def test_same_at_sorts_sid_descending(self):
        stamp = "2026-01-01T12:00:00Z"
        base = {
            "target": "cli:mock",
            "kind": "cli",
            "at": stamp,
            "activity": "done",
            "result": "RESULT: ok",
            "settled": True,
        }
        sessions = {
            "cli-aaaaaaaa-1111-2222-3333-444444444444": dict(base),
            "cli-zzzzzzzz-1111-2222-3333-444444444444": dict(base),
        }
        zero = lambda *_a, **_k: 0
        rows = history_stats.collect_rows(
            sessions,
            parse_created=_at_sec,
            raw_chars_for=lambda _sid: 0,
            conclusion_chars_for=zero,
        )
        self.assertEqual(
            [row["sid"] for row in rows],
            [
                "cli-zzzzzzzz-1111-2222-3333-444444444444",
                "cli-aaaaaaaa-1111-2222-3333-444444444444",
            ],
        )


class HistoryStatsCliTest(unittest.TestCase):
    def test_empty_target_is_rejected(self):
        import paihuo_cli as cli
        import paihuo_history as observability_cli

        args = observability_cli.read_args("history", ["--target", ""])
        with self.assertRaises(cli.CliError):
            observability_cli._range_fields(args, "history")


class HistoryStatsHttpTest(ServerCase):
    def write_registry(self, sessions):
        path = os.path.join(self.dir, "registry.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"runs": {}, "sessions": sessions}, fh)
        os.chmod(path, 0o600)

    def write_log(self, sid, text):
        logs = os.path.join(self.dir, "logs")
        os.makedirs(logs, exist_ok=True)
        path = os.path.join(logs, sid + ".md")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(path, 0o600)

    def test_history_and_stats_routes(self):
        sid = "cli-11111111-2222-3333-4444-555555555555"
        self.write_registry(
            {
                sid: {
                    "target": "acp:mock",
                    "kind": "acp",
                    "at": "2026-01-02T08:00:00Z",
                    "activity": "done",
                    "result": "done well",
                    "duration_sec": 3.5,
                    "process_exit_code": 0,
                    "settled": True,
                    "run": "run-abc123456789",
                }
            }
        )
        log_text = "noise\nRESULT: done well\n"
        self.write_log(sid, log_text)
        status, body = http_json(
            self.port,
            "GET",
            "/history",
            key=self.mod.API_KEY,
        )
        self.assertEqual(status, 200)
        self.assertEqual(body["total"], 1)
        row = body["history"][0]
        self.assertEqual(row["target"], "acp:mock")
        self.assertEqual(row["status"], "ok")
        self.assertEqual(row["exit_code"], 0)
        self.assertEqual(row["raw_output_chars"], len(log_text))
        self.assertEqual(row["conclusion_chars"], len("done well"))
        self.assertEqual(row["run"], "run-abc123456789")

        status, stats = http_json(
            self.port,
            "GET",
            "/stats?target=acp:mock",
            key=self.mod.API_KEY,
        )
        self.assertEqual(status, 200)
        self.assertEqual(stats["count"], 1)
        self.assertEqual(stats["targets"]["acp:mock"]["ok"], 1)
        self.assertIsNotNone(stats["compression_ratio"])

    def test_bad_history_limit(self):
        status, body = http_json(
            self.port,
            "GET",
            "/history?limit=0",
            key=self.mod.API_KEY,
        )
        self.assertEqual(status, 400)
        self.assertIn("limit", body["error"])

    def test_empty_target_query_is_400(self):
        for path in ("/history?target=", "/stats?target=%20"):
            status, body = http_json(self.port, "GET", path, key=self.mod.API_KEY)
            self.assertEqual(status, 400, path)
            self.assertIn("target", body["error"])


if __name__ == "__main__":
    unittest.main()