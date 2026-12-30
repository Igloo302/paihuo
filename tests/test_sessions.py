"""/sessions and /pending: one list for Island, ACP and CLI sessions."""

import json
import os
import sys
import threading
import time
import unittest
from unittest import mock

from tests.harness import STUB_CLI, ServerCase

KEYS = {
    "sid",
    "agent",
    "activity",
    "attention",
    "project",
    "preview",
    "createdAt",
    "mine",
    "kind",
    "target",
    "result",
    "duration_sec",
    "process_exit_code",
}
SCRIPTED = [STUB_CLI, "scripted", "{prompt}"]


class SessionsCase(ServerCase):
    def setUp(self):
        super().setUp()
        path = os.path.join(self.dir, "cli-targets.json")
        with open(path) as fh:
            targets = json.load(fh)
        for name, extract in (("scripted", "last-line"), ("field", "json-field:text")):
            fields = {"cmd": sys.executable, "args": SCRIPTED, "extract": extract}
            targets.append(dict(fields, name=name))
        with open(path, "w") as fh:
            json.dump(targets, fh)

    def island(self, *rows):
        """Let /sessions of the fake Island return these rows."""
        text = json.dumps(json.dumps({"v": 1, "sessions": rows}))
        self.fake_island("print(%s)\n" % text)

    def listed(self, path="/sessions"):
        rows = self.rows(path)[1]["sessions"]
        for row in rows:
            self.assertEqual(set(row), KEYS)
        return {row["sid"]: row for row in rows}

    def order(self):
        return list(self.listed())

    def script(self, target="cli:scripted", **script):
        return self.start(target, text=json.dumps(script))

    def old_entry(self, sid, log=None, **fields):
        """An entry as a version without duration, exit code or settled result left it."""
        entry = {"kind": sid[:3], "activity": "done", "expired": True}
        self.mod.record_dispatch(sid, sid[:3] + ":mock", None, dict(entry, **fields))
        if log is not None:
            with open(self.mod.acp_log_path(sid), "w", encoding="utf-8") as fh:
                fh.write(log)

    def assert_same_result(self, sid, expected):
        self.assertEqual(self.result(sid)["result"], expected)
        self.assertEqual(self.listed()[sid]["result"], expected)


class RowTest(SessionsCase):
    def test_every_row_has_the_same_fields(self):
        self.island(
            {
                "sid": "isl-000001",
                "agent": {"name": "claude"},
                "activity": "processing",
                "attention": "permission",
                "project": "site",
                "preview": {"user": "fix it"},
                "createdAt": 5,
            },
            {"sid": "isl-000002"},
        )
        self.mod.record_dispatch("isl-000001", "claude-code", None)
        done = self.start("ok")
        failed, running = self.start("cli:fail"), self.start("cli:sleep")
        self.wait(done)
        self.wait(failed)
        rows = self.listed()
        self.assertEqual(
            rows["isl-000001"],
            {
                "sid": "isl-000001",
                "agent": "claude",
                "activity": "processing",
                "attention": "permission",
                "project": "site",
                "preview": {"user": "fix it"},
                "createdAt": 5,
                "mine": True,
                "kind": "island",
                "target": "claude-code",
                "result": None,
                "duration_sec": None,
                "process_exit_code": None,
            },
        )
        other = rows["isl-000002"]
        self.assertEqual((other["mine"], other["target"]), (False, None))
        self.assertEqual((other["kind"], other["result"]), ("island", None))
        entry = self.mod.load_registry()["sessions"][done]
        self.assertEqual(
            {key: rows[done][key] for key in KEYS - {"duration_sec"}},
            {
                "sid": done,
                "agent": "acp:ok",
                "activity": "waiting_for_input",
                "attention": "",
                "project": "workspace",
                "preview": {"user": entry["preview"]},
                "createdAt": entry["at"],
                "mine": True,
                "kind": "acp",
                "target": "acp:ok",
                "result": "ok 1",
                "process_exit_code": None,
            },
        )
        self.assertEqual(rows[done]["duration_sec"], entry["duration_sec"])
        found = rows[failed]
        self.assertEqual((found["kind"], found["target"]), ("cli", "cli:fail"))
        self.assertEqual(found["result"], "FAIL exit 4: stub: no credit left")
        self.assertEqual(found["process_exit_code"], 4)
        found = rows[running]
        self.assertEqual((found["activity"], found["result"]), ("processing", ""))
        self.assertIsNotNone(found["duration_sec"])
        self.assertEqual(self.listed("/pending"), {"isl-000001": rows["isl-000001"]})

    def test_the_project_is_the_last_part_of_the_folder(self):
        folders = {
            "/Users/me/code/site": "site",
            "/Users/me/code/site/": "site",
            "/": "",
            "": "",
            None: "",
        }
        for n, (folder, project) in enumerate(folders.items()):
            sid = "cli-folder-%d" % n
            self.old_entry(sid, folder=folder)
            self.assertEqual(self.listed()[sid]["project"], project, folder)
        self.old_entry("acp-no-folder")
        self.assertEqual(self.listed()["acp-no-folder"]["project"], "")

    def test_a_row_that_is_built_while_the_session_ends_has_its_result(self):
        for target, expected in (("acp:ok", "ok 1"), ("cli:cwd", None)):
            sid = self.start(target)
            entry = self.mod.load_registry()["sessions"][sid]
            stale = dict(entry, activity="processing", result="")
            self.wait(sid)
            row = self.mod.local_row(sid, stale)
            self.assertEqual(row["result"], expected or self.result(sid)["result"])


class ResultTest(SessionsCase):
    def test_a_command(self):
        text = "checked\nRESULT: all good"
        for expected, script in (
            ("b", {"out": "a\nb\n"}),
            ("all good", {"out": "x\nRESULT: all good\n"}),
            ("all good", {"out": "RESULT: all good\nbye\n"}),
            ("all good", {"out": "RESULT: all good\nFAIL: 0, PASS: 12\n"}),
            ("FAIL: 0, PASS: 12", {"out": "FAIL: 0, PASS: 12\n"}),
            ("FAIL no tests", {"out": "RESULT: FAIL no tests\nbye\n", "code": 1}),
            ("FAIL exit 3: all good", {"out": "RESULT: all good\n", "code": 3}),
            ("FAIL extract", {}),
            ("", {"out": "RESULT:\n"}),
        ):
            sid = self.script(**dict({"code": 0}, **script))
            self.wait(sid)
            self.assert_same_result(sid, expected)
        for expected, out in (
            ("fine", json.dumps({"text": "fine"})),
            ("all good", json.dumps({"text": "RESULT: all good"})),
            ("all good", json.dumps({"text": text})),
            ("all good", "RESULT: all good\n"),
        ):
            sid = self.script("cli:field", code=0, out=out)
            self.wait(sid)
            self.assert_same_result(sid, expected)

    def test_a_command_that_is_ended(self):
        script = {"out": "RESULT: all good\n", "sleep": 30, "code": 0}
        sid = self.script(**script)
        while not self.show(sid)["items"]:
            time.sleep(0.02)
        self.assertEqual(self.listed()[sid]["result"], "")
        self.assertFalse(self.result(sid)["found"])
        self.call("POST", "/stop", {"sid": sid})
        self.assert_same_result(sid, "FAIL stopped")
        self.mod.CLI_TURN_HARD_SEC = 1
        sid = self.script(**script)
        self.wait(sid)
        self.assert_same_result(sid, "FAIL timeout after 1s")

    def test_an_agent(self):
        for name, expected in (
            ("ok", "ok 1"),
            ("wide", ""),
            ("refusal", "FAIL refusal"),
            ("result-then-error", "FAIL acp error -32603: rate limited"),
            ("bad-text-error", "FAIL acp error -32603: cut off \ufffd"),
        ):
            sid = self.start(name)
            self.wait(sid)
            self.assert_same_result(sid, expected)
            self.call("POST", "/stop", {"sid": sid})
            self.assert_same_result(sid, expected)
        for name, expected in (("cancellable", "stopped early"), ("hang", "FAIL stopped")):
            sid = self.start(name)
            self.call("POST", "/stop", {"sid": sid})
            self.assert_same_result(sid, expected)

    def test_a_new_turn_starts_without_a_result(self):
        sid = self.start("first-only")
        self.wait(sid)
        self.assert_same_result(sid, "first")
        go, finish = threading.Event(), self.mod.AcpClient._finish_turn
        self.addCleanup(go.set)

        def held(client, *args):
            go.wait(10)
            finish(client, *args)

        self.mod.AcpClient._finish_turn = held
        self.call("POST", "/send", {"sid": sid, "text": "again"})
        self.assertEqual(self.listed()[sid]["result"], "")
        go.set()
        self.wait(sid)
        self.assert_same_result(sid, "")

    def test_show_may_find_the_result_before_the_turn_is_over(self):
        go, finish = threading.Event(), self.mod.AcpClient._finish_turn
        self.addCleanup(go.set)

        def held(client, *args):
            go.wait(10)
            finish(client, *args)

        self.mod.AcpClient._finish_turn = held
        sid = self.start("ok")
        while not self.result(sid)["found"]:
            time.sleep(0.02)
        self.assertEqual(self.result(sid)["result"], "ok 1")
        self.assertEqual(self.listed()[sid]["result"], "")

    def test_lines_written_after_the_end_do_not_change_it(self):
        sid = self.script(code=0, out="RESULT: all good\n")
        self.wait(sid)
        with open(self.mod.acp_log_path(sid), "a") as fh:
            fh.write("RESULT: from a late child\n")
        self.assert_same_result(sid, "all good")
        last = self.show(sid)["items"][-1]["text"]
        self.assertEqual(last, "RESULT: from a late child")

    def test_the_list_does_not_read_the_logs(self):
        live, stopped = self.start("ok"), self.start("ok")
        sids = {live: "ok 1", stopped: "ok 1", self.script(code=0, out="b\n"): "b"}
        for sid in sids:
            self.wait(sid)
        self.call("POST", "/stop", {"sid": stopped})
        real, self.mod.read_acp_log = self.mod.read_acp_log, None
        rows = self.listed()
        self.assertEqual({sid: rows[sid]["result"] for sid in sids}, sids)
        self.mod.read_acp_log = real
        self.old_entry("cli-old", "RESULT: old\nbye\n", result="bye")
        self.mod.recover_sessions()
        self.mod.read_acp_log = None
        self.assertEqual(self.listed()["cli-old"]["result"], "old")

    def test_a_result_that_could_not_be_recorded_is_found_later(self):
        sid = self.start("slow-second")
        self.wait(sid)
        self.call("POST", "/send", {"sid": sid, "text": "again"})
        real = self.mod.save_registry

        def full(_data):
            raise OSError("disk full")

        self.mod.save_registry = full
        self.wait(sid)
        self.assert_same_result(sid, "ok 2")
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 500)
        self.mod.save_registry = real
        self.assertEqual(self.call("POST", "/stop", {"sid": sid})[0], 200)
        self.assert_same_result(sid, "ok 2")


class FullDiskTest(SessionsCase):
    """registry.json does not take the end of a turn. It is told all the same, and not taken back."""

    def told(self, sid):
        """What every way to ask says about a session that is over."""
        waited = self.call("GET", "/wait?timeout=1&sid=" + sid)[1]
        rows = self.call("GET", "/wait?timeout=1&summary=1&sids=" + sid)[1]["sessions"]
        row = self.listed()[sid]
        self.assertFalse(waited["timed_out"], waited)
        self.assertEqual({each["activity"] for each in rows + [waited]}, {row["activity"]})
        self.assertEqual({row["result"], rows[0]["result"]}, {self.result(sid)["result"]})
        return row["activity"], row["result"]

    def test_the_end_of_a_command(self):
        for target, told in (
            ("cli:echo", ("done", "answer to hello")),
            ("cli:fail", ("failed", "FAIL exit 4: stub: no credit left")),
        ):
            repair = self.full_disk()
            sid = self.start(target)
            self.wait(sid)
            self.assertEqual(self.mod.registry_session(sid)["activity"], "processing")
            self.assertEqual(self.told(sid), told)
            repair()
            self.mod.record_ends()
            self.assertEqual(self.told(sid), told)

    def test_the_end_of_a_turn_after_its_agent_has_ended(self):
        repair = self.full_disk()
        sid = self.start("ok")
        self.wait(sid)
        before = self.told(sid)
        self.assertEqual(before, ("waiting_for_input", "ok 1"))
        with self.assertRaises(OSError), mock.patch.object(self.mod, "ACP_IDLE_TTL_SEC", 0):
            self.mod.reap_acp_idle()
        self.assertEqual(self.mod.ACP_LIVE, {})
        self.assertEqual(self.told(sid), before)
        repair()
        self.mod.record_ends()
        self.assertEqual(self.told(sid), before)

    def test_an_end_is_recorded_when_paihuo_ends(self):
        """The disk may have room again by then, and the next look of paihuo never comes."""
        repair = self.full_disk()
        sid = self.start("cli:echo")
        self.wait(sid)
        told = self.told(sid)
        self.mod.stop_all("paihuo stopped")
        self.assertEqual(self.mod.registry_session(sid)["activity"], "processing")
        repair()
        self.mod.stop_all("paihuo stopped")
        entry = self.mod.registry_session(sid)
        self.assertEqual((entry["activity"], entry["result"]), told)

    def test_a_batch_comes_to_its_end(self):
        self.full_disk()
        task = {"target": "cli:echo", "text": "x"}
        body = {"tasks": [task, dict(task, timeout=30)], "wait": True, "timeout": 20}
        payload = self.call("POST", "/start", body)[1]
        self.assertFalse(payload["timed_out"], payload)
        self.assertEqual([row["status"] for row in payload["sessions"]], ["ok", "ok"])


class OldEntryTest(SessionsCase):
    ENTRIES = (
        ("cli-prefix", "RESULT: ok\n", {"result": "RESULT: ok"}, "ok"),
        ("cli-field", "{}", {"result": "RESULT: ok"}, "ok"),
        ("cli-earlier", "RESULT: ok\nbye\n", {"result": "bye"}, "ok"),
        ("cli-none", None, {"result": "bye"}, "bye"),
        ("cli-empty", None, {}, ""),
        ("cli-stopped", "RESULT: ok\n", {"result": "FAIL stopped"}, "FAIL stopped"),
        ("acp-stopped", "RESULT: early\n", {"result": "FAIL stopped"}, "early"),
        (
            "acp-failed",
            "RESULT: ok\n",
            {"result": "FAIL lost\nRESULT: ok", "activity": "failed"},
            "FAIL lost\nRESULT: ok",
        ),
        (
            "cli-cut-off",
            "RESULT: ha",
            {"result": "", "activity": "processing", "expired": False},
            "FAIL paihuo restarted",
        ),
    )

    def test_old_results_read_the_same_before_and_after_a_restart(self):
        for sid, log, fields, expected in self.ENTRIES:
            self.old_entry(sid, log, **fields)
            if fields.get("activity") != "processing":
                self.assert_same_result(sid, expected)
        self.mod.recover_sessions()
        for sid, _log, _fields, expected in self.ENTRIES:
            self.assert_same_result(sid, expected)

    def test_a_log_that_cannot_be_read_does_not_stop_the_start(self):
        self.old_entry("cli-folder", result="bye")
        os.mkdir(self.mod.acp_log_path("cli-folder"))
        self.old_entry("cli-\0", result="bye")
        self.old_entry("cli-other", "RESULT: ok\n", result="x")
        self.mod.recover_sessions()
        rows = self.listed()
        self.assertEqual([rows[s]["result"] for s in ("cli-folder", "cli-\0")], ["bye"] * 2)
        self.assertEqual(rows["cli-other"]["result"], "ok")

    def test_island_entries_are_left_alone(self):
        self.mod.record_dispatch("isl-000001", "claude", None)
        before = self.mod.load_registry()
        self.mod.recover_sessions()
        self.assertEqual(self.mod.load_registry(), before)


class OrderTest(SessionsCase):
    def test_the_newest_session_comes_first_whatever_its_kind(self):
        self.old_entry("cli-10", at="2026-01-02T10:00:00Z")
        self.old_entry("acp-12", at="2026-01-02T12:00:00Z")
        self.old_entry("cli-08", at="2026-01-02T08:00:00Z")
        times = {
            "isl-13": "2026-01-02T13:00:00.123Z",
            "isl-11": "2026-01-02T19:00:00+08:00",
            "isl-09": 1767344400,
            "isl-07": 1767337200000,
        }
        self.island(*[{"sid": sid, "createdAt": at} for sid, at in times.items()])
        hours = [sid[-2:] for sid in self.order()]
        self.assertEqual(hours, ["13", "12", "11", "10", "09", "08", "07"])
        rows = self.listed()
        self.assertEqual({sid: rows[sid]["createdAt"] for sid in times}, times)

    def test_rows_without_a_readable_time_come_last_in_their_order(self):
        odd = ["soon", None, True, {}, [1], "", "2026-13-01T00:00:00Z", 10 ** 400]
        rows = [{"sid": "odd-%d" % n, "createdAt": at} for n, at in enumerate(odd)]
        rows.insert(3, {"sid": "isl-old", "createdAt": 0})
        rows.append({"sid": "odd-8"})
        self.old_entry("cli-new")
        self.island(*rows)
        expected = ["cli-new", "isl-old"] + ["odd-%d" % n for n in range(9)]
        self.assertEqual(self.order(), expected)

    def test_not_a_number_does_not_upset_the_order(self):
        self.fake_island(
            "print('{\"sessions\": [{\"sid\": \"a\", \"createdAt\": NaN},"
            " {\"sid\": \"b\", \"createdAt\": 1}, {\"sid\": \"c\", \"createdAt\":"
            " Infinity}, {\"sid\": \"d\", \"createdAt\": 2}]}')\n"
        )
        self.assertEqual(self.order(), ["d", "b", "a", "c"])

    def test_of_two_started_in_the_same_second_the_later_comes_first(self):
        sids = ["cli-%d" % n for n in range(4)]
        for sid in sids:
            self.old_entry(sid, at="2026-01-02T10:00:00Z")
        self.assertEqual(self.order(), sids[::-1])

    def test_readable_times(self):
        noon = 1767355200
        for value in (
            "2026-01-02T12:00:00Z",
            "2026-01-02T12:00:00",
            "2026-01-02 12:00:00",
            "2026-01-02T12:00:00.000Z",
            "2026-01-02T12:00:00.000000000Z",
            "2026-01-02T12:00:00+00:00",
            "2026-01-02T20:00:00+08:00",
            "2026-01-02T20:00:00.0+0800",
            "2026-01-02T04:30:00-07:30",
            noon,
            float(noon),
            noon * 1000,
        ):
            self.assertEqual(self.mod.created_sec(value), noon, value)
        for value in ("2026-01-02T12:00:00.25Z", noon + 0.25, noon * 1000 + 250):
            self.assertEqual(self.mod.created_sec(value), noon + 0.25, value)


if __name__ == "__main__":
    unittest.main()
