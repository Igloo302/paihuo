import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, test } from "node:test";

import { withFields, type Fields } from "../src/core/frozen.ts";
import {
  historyQuestion,
  historyStatusOf,
  isDispatchEntry,
  statsQuestion,
} from "../src/core/history-stats.ts";

const ROOT = join(dirname(fileURLToPath(import.meta.url)), "../..");

function pyHistory(module: string): unknown {
  const code =
    "import json, history_stats; " +
    `print(json.dumps(${module}))`;
  const done = spawnSync("python3", ["-c", code], { cwd: ROOT, encoding: "utf8" });
  assert.equal(done.status, 0, done.stderr);
  return JSON.parse(done.stdout.trim());
}

describe("history and stats questions", () => {
  test("history limits are capped and validated", () => {
    const ok = historyQuestion((name) => (name === "limit" ? "200" : ""));
    assert.equal(ok && "limit" in ok ? ok.limit : -1, 100);
    const bad = historyQuestion((name) => (name === "limit" ? "0" : ""));
    assert.equal(bad && "status" in bad ? bad.status : 0, 400);
  });

  test("empty or whitespace target query is 400", () => {
    const present = (name: string) => name === "target";
    for (const value of ["", "   "]) {
      const history = historyQuestion((name) => (name === "target" ? value : ""), present);
      assert.equal(history && "status" in history ? history.status : 0, 400);
      const stats = statsQuestion((name) => (name === "target" ? value : ""), present);
      assert.equal(stats && "status" in stats ? stats.status : 0, 400);
    }
    const ok = historyQuestion((name) => (name === "target" ? "cli:mock" : ""), present);
    assert.equal(ok && "target" in ok ? ok.target : "", "cli:mock");
  });

  test("queued activity maps to running status", () => {
    assert.equal(historyStatusOf("queued", ""), "running");
    assert.equal(historyStatusOf("processing", ""), "running");
    assert.equal(historyStatusOf("done", "RESULT: ok"), "ok");
    const pyStatus = pyHistory('history_stats.status_of("queued", "")') as string;
    assert.equal(historyStatusOf("queued", ""), pyStatus);
  });

  test("missing activity is done like session listing", () => {
    for (const missing of ["null", '""'] as const) {
      const py = pyHistory(`history_stats.status_of(${missing}, "RESULT: ok")`) as string;
      assert.equal(historyStatusOf(missing === "null" ? null : "", "RESULT: ok"), py);
    }
  });

  test("equal at sorts sid descending", () => {
    type Row = { readonly at: number; readonly sid: string };
    const rows: Row[] = [
      { at: 1_000, sid: "cli-aaaaaaaa" },
      { at: 1_000, sid: "cli-zzzzzzzz" },
      { at: 2_000, sid: "cli-bbbbbbbb" },
    ];
    rows.sort((left, right) => (left.at === right.at ? right.sid.localeCompare(left.sid) : right.at - left.at));
    assert.deepEqual(
      rows.map((row) => row.sid),
      ["cli-bbbbbbbb", "cli-zzzzzzzz", "cli-aaaaaaaa"],
    );
  });

  test("local row selection matches Python", () => {
    const cases: Fields[] = [
      { target: "echo:one", kind: "acp", plugin: "echo" },
      { target: "cli:mock" },
      { target: "grokbot:desktop" },
      { target: "cli:mock", node: "tokyo" },
      { target: "island:foo", kind: "island" },
    ];
    for (const entry of cases) {
      const py = pyHistory(`history_stats.is_dispatch_entry(${JSON.stringify(entry)})`) as boolean;
      const ts = isDispatchEntry(withFields(undefined, entry));
      assert.equal(ts, py, JSON.stringify(entry));
    }
  });
});