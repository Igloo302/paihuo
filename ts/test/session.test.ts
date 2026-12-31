import assert from "node:assert/strict";
import { test } from "node:test";

import {
  begunSeconds, entryNow, isKind, kindOf, newestFirst, rowOf, rowsOf, sessionOf, sidOf, sidProblem,
} from "../src/core/session.ts";
import { Store } from "../src/core/store.ts";
import { Float, isJsonObject, parseJson, writeJson } from "../src/os/json.ts";
import { coreVectors, entryOf, installation } from "./core-help.ts";
import { handStore } from "./store-help.ts";

test("when a session has begun, in the one form that paihuo writes", () => {
  for (const { at, seconds } of coreVectors.begun) assert.equal(begunSeconds(entryOf({ at })), seconds, JSON.stringify(at));
  assert.equal(begunSeconds(entryOf({})), null);
});

test("the sessions of a run", async (t) => {
  for (const { runs, sids } of coreVectors.runs) {
    const { registry, clock } = installation(t, `{"runs": ${runs}}`);
    assert.deepEqual((await Store.open(registry, { clock })).run("r"), sids, runs);
  }
});

test("what runs a session", () => {
  for (const [fields, kind] of [
    [{ kind: "acp", target: "echo:one" }, "acp"],
    [{ target: "acp:x" }, "acp"],
    [{ kind: "acp", target: "cli:x" }, "cli"],
    [{ kind: "a2a", target: "cli:x" }, "cli"],
    [{ kind: "a2a" }, "a2a"],
    [{ target: "a2a:x" }, null], // The other version has never written that.
    [{ target: "gemini:web" }, null], // It is a plugin now; old sessions count by kind only.
    [{ kind: "gemini", target: "gemini:web" }, "gemini"],
    [{ target: "acp" }, null],
    [{ kind: ["acp"], target: ["acp:x"] }, null],
    [{ target: "claude" }, null],
    [{}, null],
  ] as const) {
    assert.equal(kindOf(entryOf(fields)), kind, JSON.stringify(fields));
  }
  const both = entryOf({ kind: "acp", target: "cli:x" });
  assert.deepEqual((["acp", "cli", "a2a"] as const).map((kind) => isKind(both, kind)), [true, true, false]);
  assert.equal(isKind(undefined, "acp"), false);
});

test("while a turn runs, its time counts, until somebody says how long it has taken", async (t) => {
  const { store, disk, clock } = await handStore(t, { sessions: { "cli-1": { kind: "cli", duration_sec: 7.5 } } });
  const seconds = (): string => writeJson(entryNow(store, "cli-1")?.get("duration_sec") ?? null);
  await clock.advance(1000);
  assert.deepEqual([seconds(), entryNow(store, "none")], ["7.5", undefined]);
  store.change("cli-1", "begin", { activity: "processing", duration_sec: null });
  assert.equal(seconds(), "0.0");
  await clock.advance(1260);
  assert.equal(seconds(), "1.3");
  assert.deepEqual(rowsOf(store).map((row) => row["duration_sec"]), [new Float(1.3)]);
  assert.equal(store.get("cli-1")?.get("duration_sec"), null); // It is not in the file.
  // The command has ended, but what it has started may still write.
  store.change("cli-1", "progress", { duration_sec: new Float(1.3) });
  await clock.advance(5000);
  assert.equal(seconds(), "1.3");
  store.change("cli-1", "end", { activity: "done" });
  assert.equal(seconds(), "1.3");
  await disk.end();
});

test("while a session is about to have a next turn, everybody is told that it is at work", async (t) => {
  const old = { kind: "acp", target: "acp:x", activity: "done", result: "fine", settled: true, expired: true, duration_sec: 2.5, process_exit_code: 9 };
  const { store, clock } = await handStore(t, { sessions: { "acp-1": old } });
  const callOff = store.prepare("acp-1");
  await clock.advance(1500);
  const [row] = rowsOf(store);
  assert.deepEqual([row?.["activity"], row?.["result"], row?.["process_exit_code"]], ["processing", "", null]);
  assert.deepEqual(row?.["duration_sec"], new Float(1.5));
  callOff();
  assert.deepEqual(rowsOf(store).map(({ activity, result }) => [activity, result]), [["done", "fine"]]);
});

test("the project is the last name in the folder, and an odd folder does not take minutes", () => {
  const project = (folder: string): unknown => rowOf("acp-1", entryOf({ kind: "acp", folder }))["project"];
  assert.deepEqual(["/a/b", "/a/b//", "b", "/", "", "a/ b "].map(project), ["b", "b", "b", "", "", " b "]);
  const began = performance.now();
  assert.equal(project(`${"/".repeat(1_000_000)}x`), "x");
  assert.ok(performance.now() - began < 5000);
});

test("a sid may be cut to six characters if it fits only one session", async (t) => {
  const acp = { kind: "acp" };
  const others = { "acp-c1": { target: "claude" }, "acp-c12": acp, "x-odd": 5, "a2a-\u{1f600}1": { kind: "a2a" } };
  const sessions = { "acp-aa1": acp, "acp-aa2": acp, "acp-b\u{1f600}1": acp, ...others };
  const { registry, clock } = installation(t, { runs: {}, sessions });
  const store = await Store.open(registry, { clock });
  const found = (sid: string): unknown => sidOf(store, sid) ?? sidProblem(store, sid)?.status ?? "not ours";
  for (const [sid, expected] of [
    ["acp-aa1", "acp-aa1"],
    ["acp-aa", 409],
    ["acp-b", 404], // Five characters.
    ["acp-b\u{1f600}", "acp-b\u{1f600}1"], // Six: an emoji is one.
    ["a2a-\u{1f600}", 404], // And here they are five.
    ["acp-c1", "acp-c12"], // The first one is of Vibe Island.
    ["acp-zz", 404],
    ["acp-", 404],
    ["x-odd", "not ours"],
    ["", "not ours"],
  ] as const) {
    assert.equal(found(sid), expected, sid);
  }
});

test("a sid that may stand for sessions of two kinds is of the first one", async (t) => {
  const sessions = {
    "twofold-1": { kind: "a2a", target: "cli:x" },
    "twofold-2": { kind: "acp", target: "cli:x" },
    "island-1": { target: "claude" },
  };
  const { registry, clock } = installation(t, { runs: {}, sessions });
  const store = await Store.open(registry, { clock });
  // As in Python, the short one fits because only one of the two is of this kind.
  const found = ["twofold-1", "twofold-2", "twofold", "island-1", "none"].map((sid) => sessionOf(store, sid));
  const [first, second] = [{ kind: "cli", sid: "twofold-1" }, { kind: "acp", sid: "twofold-2" }];
  assert.deepEqual(found, [first, second, second, null, null]);
});

test("the newest comes first, and what has no time comes last in its old order", () => {
  const at = ["2026-01-01T00:00:00Z", null, "2026-01-01T00:00:01Z", 5, "soon", "2026-01-01T00:00:00Z"];
  const rows = at.map((createdAt, n) => ({ createdAt, n }));
  assert.deepEqual(newestFirst(rows).map(({ n }) => n), [2, 0, 5, 3, 1, 4]);
  assert.deepEqual(rows.map(({ n }) => n), [0, 1, 2, 3, 4, 5]);
  assert.ok(isJsonObject(parseJson("{}")));
});
