/** Targets and sessions of other machines, as the Core has them. What an answer of a node means is in nodes.test.ts, and tasks of a batch are in node-tasks.test.ts. */

import assert from "node:assert/strict";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import type { Answer, Caller } from "../src/core/core.ts";
import { isRoute } from "../src/core/node-sessions.ts";
import type { FarTask } from "../src/core/node-sessions.ts";
import type { StoreParts } from "../src/core/store.ts";
import { wait } from "../src/core/wait.ts";
import { Island } from "../src/core/island.ts";
import { STOP_MS } from "../src/core/turns.ts";
import { HandClock } from "../src/os/clock.ts";
import { replaceFile } from "../src/os/files.ts";
import { isJsonObject, parseJson, writeJson } from "../src/os/json.ts";
import type { JsonObject } from "../src/os/json.ts";
import { Raw } from "./a2a-help.ts";
import { shell, writeTargets } from "./cli-help.ts";
import { installation } from "./core-help.ts";
import { until } from "./help.ts";
import { HandCommand } from "./island-help.ts";
import { Box, farRunner, me, said, writeNodes } from "./node-help.ts";
import type { Boxes, FarOptions } from "./node-help.ts";
import { full } from "./store-help.ts";

const hop: Caller = { ...me, hop: true };
const GONE = { status: 410, body: { error: "node is gone" } };
const NO_HOP = { status: 400, body: { error: "no second hop" } };
const PAGE = { limit: null, offset: 0, extract: "" };

function objectIn(text: string): JsonObject {
  const found = parseJson(text);
  assert.ok(isJsonObject(found));
  return found;
}

const plain = ({ status, body }: Answer): { status: number; body: Record<string, unknown> } => ({ status, body: JSON.parse(writeJson(body)) as Record<string, unknown> });
const rowsIn = (answer: Answer | ReturnType<typeof plain>): Record<string, unknown>[] => {
  const { status, body } = plain(answer as Answer);
  assert.equal(status, 200, JSON.stringify(body));
  const all = typeof body["stdout"] === "string" ? (JSON.parse(body["stdout"]) as Record<string, unknown>) : body;
  return (all["sessions"] ?? all["targets"]) as Record<string, unknown>[];
};
const task = (fields = '{"text": "x"}', run: string | null = null): Omit<FarTask, "target"> => ({ run, fields: objectIn(fields) });

async function begun(t: TestContext, parts: StoreParts = {}, sessions: object = {}) {
  const boxes: Box[] = [];
  let core: Core | null = null;
  t.after(async () => {
    await core?.stopAgents();
    await core?.end();
  });
  const place = installation(t, { sessions });
  const { folder, say } = place;
  const box = async (...names: string[]): Promise<Box[]> => {
    for (const _ of names) boxes.push(await Box.listening(t));
    return boxes.slice(-names.length);
  };
  writeTargets(folder, [shell("echo", 'echo "RESULT: $1"'), shell("waits", 'n=0; while [ ! -e ../go ] && [ $n -lt 600 ]; do sleep 0.05; n=$((n+1)); done; echo over')]);
  mkdirSync(join(folder, "home"));
  core = await Core.prepare({ folder, home: join(folder, "home"), keepDays: 0, say, environment: process.env, ...parts });
  await core.begin();
  const ours = core;
  const start = async (target: string, run: string | null = null): Promise<string> => {
    const far = await ours.startFar(me, target, () => task(undefined, run));
    const { status, body } = far ?? (await ours.start(me, { target, text: "hello", report: false, run, folder: null, model: null, effort: null }));
    assert.equal(status, 200, JSON.stringify(body));
    return String(body["sid"]);
  };
  /** Nowhere may the key of a node be. */
  const noKeys = (...answers: unknown[]): void => {
    const all = [place.readRegistry(), ...place.said, ...answers.map((one) => JSON.stringify(one))].join("\n");
    for (const { key } of boxes) assert.ok(!all.includes(key), "the key of a node");
  };
  return { ...place, core: ours, box, start, noKeys, config: (nodes: Boxes) => writeNodes(folder, nodes) };
}

describe("a session on a node", () => {
  test("from its start to its end: the node does the work, and this paihuo knows its name", async (t) => {
    const { core, box, config, readRegistry, noKeys } = await begun(t);
    const [far] = await box("box");
    assert.ok(far);
    config({ box: far });
    const started = await core.startFar(me, "box/cli:stub", () => task('{"text": " do it ", "report": 1, "more": [null]}', "night"));
    const sid = "box/cli-stub-1";
    assert.deepEqual(started && plain(started), { status: 200, body: { exit_code: 0, stdout: `{"sid": "${sid}"}`, stderr: "", sid, node: "box", run: "night" } });
    assert.deepEqual(far.asked("/start"), [{ text: " do it ", report: 1, more: [null], target: "cli:stub" }]);
    assert.ok(!JSON.stringify(far.heard).includes("night"), "the node does not hear of the run");
    const { runs, sessions } = JSON.parse(readRegistry()) as { runs: object; sessions: Record<string, { at: string }> };
    const at = sessions[sid]?.at;
    assert.match(String(at), /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/);
    assert.deepEqual([Object.entries(sessions[sid] ?? {}), runs], [[["target", "box/cli:stub"], ["run", "night"], ["at", at], ["node", "box"]], { night: [{ sid, at }] }]);

    const waited = plain(await core.wait(me, { sid, timeout: 5 }));
    assert.deepEqual(waited, { status: 200, body: { sid, activity: "done", timed_out: false, duration_sec: 1.5, process_exit_code: 0 } });
    const shown = plain(await core.show(me, { ...PAGE, sid }));
    assert.deepEqual(shown.body, { exit_code: 0, stdout: `{"sid": "${sid}", "markdown": "fine", "items": [{"text": "fine"}]}`, stderr: "" });
    assert.equal((await core.show(me, { ...PAGE, sid, extract: "result" })).body["result"], "fine");
    const done = { exit_code: 0, stdout: "", stderr: "" };
    assert.deepEqual(plain(await core.send(me, { sid: ` ${sid} `, text: "more", more: objectIn('{"steer": "yes"}') })).body, { ...done, sid });
    assert.deepEqual(far.asked("/send"), [{ text: "more", steer: "yes", sid: "cli-stub-1" }]);
    for (const answer of [core.stop(me, sid), core.resume(me, "restart", sid), core.archive(me, sid)]) assert.deepEqual(plain(await answer).body, done);
    const [own, theirs] = [{ sid: "cli-stub-1", mine: true, run: "night" }, { sid: "cli-other", mine: false, run: null }];
    far.change("cli-other", { attention: "question", run: "theirs", node: "x" });
    const [listed, pending] = [await core.sessions(me), await core.pending(me)];
    assert.deepEqual(rowsIn(listed).map((row) => [row["sid"], row["node"], row["mine"], row["run"]]), [own, theirs].map((row) => [`box/${row.sid}`, "box", row.mine, row.run]));
    assert.deepEqual(rowsIn(pending).map((row) => row["sid"]), ["box/cli-other"]);
    assert.deepEqual([plain(listed).body["nodes"], (await core.counts()).nodes], [{ box: "ok" }, 1]);
    noKeys(started, listed, pending, shown);
  });

  test("a turn of it is none of ours: there is no time and no place for it here", async (t) => {
    const { far, store, config } = await farRunner(t);
    const box = await Box.listening(t);
    config({ box });
    const changes: string[] = [];
    store.on(({ sid, why }) => changes.push(`${why} ${sid}`));
    const place = await far.placeOf("box/cli:stub", false);
    assert.ok(isRoute(place));
    // A node may give the same name twice. Then the last one counts.
    box.script("/start", { sid: "cli-1" });
    for (const run of ["one", "two"]) assert.equal((await far.start(place, { ...task(undefined, run), target: "box/cli:stub" })).status, 200);
    assert.deepEqual(changes, ["elsewhere box/cli-1", "elsewhere box/cli-1"]);
    assert.deepEqual([store.isRunning("box/cli-1"), store.turnOf("box/cli-1"), store.run("one"), store.run("two")], [false, 0, ["box/cli-1"], ["box/cli-1"]]);
    assert.equal(store.get("box/cli-1")?.get("run"), "two");
  });

  test("nothing is sent twice, and nothing is started that has no name", async (t) => {
    const { core, box, config, readRegistry, start } = await begun(t);
    const [far] = await box("box");
    assert.ok(far);
    config({ box: far });
    const before = readRegistry();
    const [begin, send] = [() => core.startFar(me, "box/cli:stub", () => task()), () => core.send(me, { sid: "box/cli-1", text: "x" })];
    for (const [reply, status, error] of [
      [new Raw(), 504, "no answer from node"], [new Raw(200, '{"exit', { "Content-Length": "900" }), 504, "no answer from node"], [new Raw(200, "<html>"), 502, "invalid answer from node"],
      [said(201, { sid: "cli-1" }), 502, "invalid answer from node"], [new Raw(302, "{}", { Location: "/x" }), 502, "invalid answer from node"], [said(429, { error: "cli concurrency limit" }), 429, "cli concurrency limit"],
      [said(401, {}), 502, "node refused the key"], [said(503, { error: "paihuo is stopping" }), 503, "paihuo is stopping"],
    ] as const) {
      far.script("/start", reply).script("/send", reply);
      far.heard.length = 0;
      for (const ask of [begin, send]) {
        const answer = await ask();
        const { error: words, node, stderr } = answer?.body ?? {};
        assert.deepEqual([answer?.status, words, node], [status, error, "box"]);
        if (error.includes("answer from node")) assert.match(String(stderr), /; the task may be running all the same: \/sessions shows it$/);
      }
      assert.deepEqual(far.heard.map(({ path }) => path), ["/start", "/send"]);
    }
    for (const sid of [undefined, 5, "", null, ["x"], "x".repeat(1000)]) {
      far.script("/start", { exit_code: 0, sid });
      const answer = await begin();
      assert.deepEqual([answer?.status, answer?.body["run"], answer?.body["node"]], [200, undefined, "box"]);
    }
    assert.equal(readRegistry(), before);
    far.script("/start", null);
    assert.equal(await start("box/cli:stub"), "box/cli-stub-1");
  });

  test("runs all the same if the disk does not take its name, and the answer says so", async (t) => {
    let isFull = false;
    const { core, box, config, start } = await begun(t, { disk: async (path, text) => (isFull ? Promise.reject(full()) : replaceFile(path, text)) });
    const [far] = await box("box");
    assert.ok(far);
    config({ box: far });
    isFull = true;
    const answer = await core.startFar(me, "box/cli:stub", () => task(undefined, "r"));
    assert.deepEqual(answer && plain(answer).body, { exit_code: 0, stdout: '{"sid": "box/cli-stub-1"}', stderr: "", sid: "box/cli-stub-1", node: "box", registry_error: "[Errno 28] No space left on device" });
    isFull = false;
    assert.equal((await core.wait(me, { run: "r", timeout: 1, summary: null })).status, 404);
    assert.equal((await core.wait(me, { sid: "box/cli-stub-1", timeout: 5 })).body["activity"], "done");
    assert.equal(await start("box/cli:stub", "r"), "box/cli-stub-2");
  });

  test("on a node that is not in the file any more", async (t) => {
    const { core, box, config, start } = await begun(t);
    const [far, other] = await box("box", "other");
    assert.ok(far && other);
    config({ box: far });
    const [sid, own] = [await start("box/cli:stub", "r"), await start("cli:echo", "r")];
    await core.wait(me, { sid: own, timeout: 20 });
    far.heard.length = 0;
    config({ other });
    const asked = (some: string) => [
      core.show(me, { ...PAGE, sid: some }), core.wait(me, { sid: some, timeout: 5 }), core.send(me, { sid: some, text: "x" }), core.stop(me, some), core.archive(me, some), core.resume(me, "resume", some),
      core.transcript(me, new Map([["sid", some]])),
    ];
    for (const some of [sid, sid.slice(0, 7)]) for (const answer of asked(some)) assert.deepEqual(await answer, GONE);
    // The others in its run can still be waited for.
    const run = plain(await core.wait(me, { run: "r", timeout: 1, summary: null }));
    assert.deepEqual([run.body["timed_out"], rowsIn(run).map((row) => [row["sid"], row["activity"], row["error"]])], [true, [[sid, null, "node is gone"], [own, "done", undefined]]]);
    const [row] = rowsIn(await core.wait(me, { sids: [sid, own], timeout: 5, summary: true }));
    const nothing = { duration_sec: null, process_exit_code: null };
    assert.deepEqual(row, { sid, activity: "failed", ...nothing, target: "box/cli:stub", error: "node is gone", result: "FAIL node is gone", status: "failed" });
    assert.deepEqual([far.heard, rowsIn(await core.sessions(me)).map((one) => one["sid"])], [[], [own]]);
    config({ box: far });
    assert.equal((await core.show(me, { ...PAGE, sid, extract: "result" })).body["result"], "fine");
    // The text of a conversation there is for later, and no reason to say that it is gone.
    const later = "conversations on other machines are not in the TypeScript version of paihuo yet";
    assert.deepEqual(await core.transcript(me, new Map([["sid", sid]])), { status: 501, body: { error: later } });
  });
});

test("another paihuo gets only what is on this machine", async (t) => {
  const { core, box, config, start } = await begun(t);
  const [far] = await box("box");
  assert.ok(far);
  config({ box: far });
  const [sid, own] = [await start("box/cli:stub", "far"), await start("cli:echo", "near")];
  await core.wait(me, { sid: own, timeout: 20 });
  far.heard.length = 0;
  const batch = { run: "batch", timeout: 20, most: 4, tasks: ["box/cli:stub", "cli:echo"].map((target, n) => ({ id: `t${n}`, limit: null, task: { target, text: "x", report: false, folder: null, model: null, effort: null } })) };
  const answers = [
    core.startFar(hop, "box/cli:stub", () => assert.fail("nobody needs the task")), core.show(hop, { ...PAGE, sid }), core.wait(hop, { sid, timeout: 5 }), core.wait(hop, { sids: [own, sid], timeout: 5, summary: true }),
    core.wait(hop, { run: "far", timeout: 5, summary: null }), core.wait(hop, { run: "far", timeout: 5, summary: true }), core.send(hop, { sid, text: "x" }), core.stop(hop, sid), core.archive(hop, sid), core.resume(hop, "resume", sid),
  ];
  for (const [n, answer] of answers.entries()) assert.deepEqual(await answer, NO_HOP, String(n));
  // Only the tasks for a third machine fail. But then the batch as a whole is one of several machines.
  assert.deepEqual(rowsIn(await core.startBatch(hop, batch)).map((row) => row["result"]), ["FAIL no second hop", "x"]);
  assert.deepEqual([await core.wait(hop, { run: "batch", timeout: 5, summary: null }), (await core.wait(me, { run: "batch", timeout: 5, summary: null })).status], [NO_HOP, 200]);
  // One of our own does too, also if the third machine is not in the file any more.
  assert.equal((await core.startBatch(me, { ...batch, run: "own" })).status, 200);
  config({});
  assert.deepEqual([await core.wait(hop, { run: "own", timeout: 5, summary: null }), (await core.wait(me, { run: "own", timeout: 5, summary: null })).status], [NO_HOP, 200]);
  config({ box: far });
  far.heard.length = 0;
  for (const answer of [core.targets(hop), core.sessions(hop), core.pending(hop)]) {
    const found = await answer;
    assert.deepEqual([found.body["nodes"], rowsIn(found).filter((row) => row["node"] !== undefined)], [undefined, []]);
  }
  assert.deepEqual(far.heard, []);
  assert.equal((await core.wait(hop, { run: "near", timeout: 5, summary: null })).status, 200);
});

describe("the lists", () => {
  test("have the rows of all nodes after ours, and one that does not answer keeps the others waiting only for a moment", async (t) => {
    const { far, config } = await farRunner(t, { pace: { listMs: 3000 } });
    const [slow, one, two] = [await Box.listening(t), await Box.listening(t), await Box.listening(t)];
    slow.script("/targets", () => new Promise<never>(() => undefined));
    const seen: string[] = [];
    // Each waits for the other, so they have to be asked at the same time.
    for (const [box, name] of [[one, "one"], [two, "two"]] as const) box.script("/targets", async () => (seen.push(name), await until("both are asked", () => seen.length === 2), null));
    config([["two", two], ["slow", slow], ["2026", { url: "http://127.0.0.1:1", token_file: "none" }], ["one", one]]);
    const list = await far.list(me, "targets");
    assert.deepEqual(list?.rows.map((row) => row.get("id")), ["two/cli:stub", "one/cli:stub"]);
    assert.deepEqual([...(list?.states ?? [])], [["two", "ok"], ["slow", "no answer from node: timed out"], ["2026", "node unreachable: token_file cannot be read: No such file or directory"], ["one", "ok"]]);
    config({});
    assert.equal(await far.list(me, "targets"), null);
  });
});

/** What a wait needs, with nodes and nothing else. */
async function waiting(t: TestContext, options: FarOptions = {}) {
  const runner = await farRunner(t, options);
  const { store, far, parts } = runner;
  const all = { store, far, clock: parts.clock, ending: parts.ending, island: new Island(new HandCommand(), parts.clock) };
  return { ...runner, ask: (question: Parameters<typeof wait>[2], caller = me) => wait(all, caller, question) };
}

const far = (run: string) => ({ target: "box/cli:stub", run, at: "2026-12-24T01:02:03Z", node: "box" });

describe("a wait", () => {
  test("for several sessions here and there, with their conclusions", async (t) => {
    const { core, box, config, start, folder } = await begun(t);
    const [one, off] = await box("box", "off");
    assert.ok(one && off);
    config({ box: one, off });
    const sids = [await start("box/cli:stub", "r"), await start("cli:waits", "r"), await start("box/cli:stub", "r"), await start("off/cli:stub", "other")];
    one.change("cli-stub-1", { activity: "failed", result: "FAIL  no\ntests", process_exit_code: 3 });
    one.change("cli-stub-2", { activity: "processing" });
    off.close();
    const early = plain(await core.wait(me, { sids: [...sids, "box/cli-none"], timeout: 1, summary: true }));
    const [failed, ours, runs, gone, none] = rowsIn(early);
    assert.deepEqual(failed, { sid: sids[0], activity: "failed", duration_sec: 1.5, process_exit_code: 3, target: "box/cli:stub", result: "FAIL no tests", status: "failed" });
    assert.deepEqual([ours?.["status"], runs?.["status"], runs?.["activity"], early.body["timed_out"]], ["running", "running", "processing", true]);
    assert.deepEqual(gone, { sid: sids[3], activity: null, duration_sec: null, process_exit_code: null, target: "off/cli:stub", error: "node unreachable", stderr: "cannot connect: Connection refused", result: "", status: "failed" });
    assert.deepEqual([none?.["activity"], none?.["error"], none?.["status"], none?.["result"]], ["missing", undefined, "failed", ""]);
    const waits = [core.wait(me, { run: "r", timeout: 60, summary: null }), core.wait(me, { run: "r", timeout: 60, summary: true })];
    writeFileSync(join(folder, "go"), "");
    await core.wait(me, { sid: sids[1] ?? "", timeout: 20 });
    one.change("cli-stub-2", { activity: "waiting_for_input", attention: "input-required", result: "" });
    const [bare, told] = await Promise.all(waits);
    assert.ok(bare && told);
    assert.deepEqual(rowsIn(bare).map((row) => row["activity"]), ["failed", "done", "waiting_for_input"]);
    assert.equal(told.body["summary"], `2/3 ok, 1 failed\n- [failed] box/cli:stub (${sids[0]}): FAIL no tests\n- [ok] cli:waits (${sids[1]}): over\n- [ok] box/cli:stub (${sids[2]}): attention: input-required`);
  });

  test("goes on while a node is away, and ends when its time is up", async (t) => {
    const { ask, config } = await waiting(t, { pace: { retryMs: 100 }, registry: { runs: { r: [{ sid: "box/cli-1" }] }, sessions: { "box/cli-1": far("r") } } });
    const box = await Box.listening(t);
    config({ box });
    box.change("cli-1");
    const single = { sid: "box/cli-1", timeout: 30 };
    for (const replies of [[new Raw(), null], [new Raw(502, "<html>"), null], [said(200, { activity: "processing", timed_out: true }), null]]) {
      box.script("/wait", ...replies);
      assert.equal((await ask(single)).body["activity"], "done");
      box.script("/wait", ...replies);
      assert.equal(rowsIn(await ask({ run: "r", timeout: 30, summary: null }))[0]?.["activity"], "done");
    }
    // These stay as they are: another question would not help.
    for (const [reply, status, error] of [[said(410, { error: "x" }), 410, "x"], [said(500, { error: "x" }), 500, "x"], [said(401, {}), 502, "node refused the key"], [said(200, {}), 502, "invalid answer from node"]] as const) {
      box.script("/wait", reply);
      box.heard.length = 0;
      const { status: found, body } = await ask(single);
      assert.deepEqual([found, body["error"], body["node"], box.heard.length], [status, error, "box", 1]);
    }
    box.close();
    const { status, body } = await ask({ ...single, timeout: 1 });
    assert.deepEqual([status, body["error"]], [502, "node unreachable"]);
    const run = await ask({ run: "r", timeout: 1, summary: null });
    assert.deepEqual([run.body["timed_out"], rowsIn(run)[0]?.["error"]], [true, "node unreachable"]);
  });

  test("a conclusion that does not come is no conclusion", async (t) => {
    const { ask, config } = await waiting(t, { pace: { fetchMs: 3000 } });
    const box = await Box.listening(t);
    config({ box });
    box.change("cli-1");
    const outcome = async (...replies: Parameters<Box["script"]>[1][]) => {
      box.script("/show", ...replies);
      box.heard.length = 0;
      const [row] = rowsIn(await ask({ sids: ["box/cli-1"], timeout: 5, summary: true }));
      return [row?.["activity"], row?.["status"], row?.["result"], row?.["error"], box.asked("/show").length > 1];
    };
    const unclear = (why: string, again: boolean): unknown[] => {
      return ["done", "failed", "", `the turn is over, but its conclusion could not be fetched: wait again, or use show with extract=result (${why})`, again];
    };
    assert.deepEqual(await outcome(new Raw(), null), ["done", "ok", "fine", undefined, true]);
    assert.deepEqual(await outcome(said(500, { error: "x" }), null), ["done", "ok", "fine", undefined, true]);
    assert.deepEqual(await outcome({ found: false, exit_code: 1, stderr: "closed" }, null), ["done", "ok", "fine", undefined, true]);
    assert.deepEqual(await outcome({ found: true, exit_code: 1, result: "RESULT" }), ["done", "ok", "RESULT", undefined, false]);
    assert.deepEqual(await outcome({ found: false, exit_code: 0, result: "" }), ["done", "ok", "", undefined, false]);
    assert.deepEqual(await outcome(said(404, { error: "sid not found" })), unclear("sid not found", false));
    assert.deepEqual(await outcome({ exit_code: 0 }), unclear("invalid answer from node", false));
    assert.deepEqual(await outcome(new Raw()), unclear("no answer from node", true));
    assert.deepEqual(await outcome({ found: false, exit_code: 1 }), unclear("show failed", true));
  });

  test("a session that the node does not know is missing: one of its Vibe Island only after a while", async (t) => {
    const { ask, config } = await waiting(t, { pace: { retryMs: 100, missingMs: 1000 } });
    const box = await Box.listening(t);
    config({ box });
    const [soon, late] = [ask({ sids: ["box/cli-1"], timeout: 60, summary: true }), ask({ sids: ["box/isl-1"], timeout: 60, summary: true })];
    const row = { duration_sec: null, process_exit_code: null, result: "", status: "failed" };
    assert.deepEqual(rowsIn(await soon), [{ sid: "box/cli-1", activity: "missing", ...row }]);
    assert.deepEqual(rowsIn(await late), [{ sid: "box/isl-1", activity: "missing", ...row }]);
    assert.ok(box.asked("/wait").filter(({ sid }) => sid === "isl-1").length > 1);
    assert.deepEqual(plain(await ask({ sid: "box/isl-1", timeout: 5 })), { status: 404, body: { error: "sid not found", node: "box" } });
  });

  test("ends there as soon as nobody waits here any more", async (t) => {
    const { ask, config, ending } = await waiting(t, { registry: { runs: { r: [{ sid: "box/cli-1" }] }, sessions: { "box/cli-1": far("r") } } });
    const box = await Box.listening(t);
    config({ box });
    box.change("cli-1", { activity: "processing" });
    const all = (caller: Caller) => [ask({ sid: "box/cli-1", timeout: 60 }, caller), ask({ run: "r", timeout: 60, summary: null }, caller), ask({ sids: ["box/cli-1"], timeout: 60, summary: true }, caller)];
    const leave = new AbortController();
    const left = all({ ...me, gone: leave.signal }).map((asked) => assert.rejects(asked, /the client has gone/));
    await until("three questions are there", () => box.open === 3);
    leave.abort(new Error("the client has gone"));
    await Promise.all(left);
    await until("nobody asks any more", () => box.open === 0);
    const stopped = all(me);
    await until("three others are there", () => box.open === 3);
    // One of them has had an answer already, and that is not the end.
    box.script("/wait", { activity: "processing", timed_out: true }, null);
    stopped.push(ask({ sid: "box/cli-1", timeout: 60 }));
    await until("it asks again", () => box.heard.length === 8 && box.open === 4);
    ending.abort();
    for (const answer of await Promise.all(stopped)) assert.deepEqual(answer, { status: 503, body: { error: "paihuo is stopping" } });
    await until("they have ended, too", () => box.open === 0);
  });
});

test("the end of paihuo waits a moment for a task that has just gone out", async (t) => {
  const { core, box, config, readRegistry } = await begun(t);
  const [one] = await box("box");
  assert.ok(one);
  config({ box: one });
  const go = Promise.withResolvers<null>();
  one.script("/start", () => go.promise);
  const starts = core.startFar(me, "box/cli:stub", () => task(undefined, "r"));
  await until("it has gone out", () => one.heard.length === 1);
  let isOver = false;
  const end = core.stopAgents().then(() => (isOver = true));
  await new Promise((resolve) => setTimeout(resolve, 100));
  assert.equal(isOver, false);
  go.resolve(null);
  assert.equal((await starts)?.body["sid"], "box/cli-stub-1");
  await end;
  core.giveUp();
  assert.match(readRegistry(), /"box\/cli-stub-1"/); // Nobody else knows that it runs there.
  const stopping = { status: 503, body: { error: "paihuo is stopping" } };
  assert.deepEqual([await core.startFar(me, "box/cli:stub", () => task()), await core.send(me, { sid: "box/cli-stub-1", text: "x" })], [stopping, stopping]);
  assert.equal(one.heard.length, 1);
});

test("a task that is on its way does not outlive paihuo, even if nobody has waited for it", async (t) => {
  const { far, config, ending } = await farRunner(t);
  const box = await Box.listening(t);
  config({ box });
  box.script("/start", () => new Promise<never>(() => undefined));
  const place = await far.placeOf("box/cli:stub", false);
  assert.ok(isRoute(place));
  const start = far.start(place, { ...task(), target: "box/cli:stub" });
  await until("it has gone out", () => box.heard.length === 1);
  ending.abort();
  assert.equal((await start).status, 504);
});

test("the end of paihuo waits for all of them together, and a batch still tells what it knows", async (t) => {
  const clock = new HandClock();
  const { core, box, config } = await begun(t, { clock });
  const [one] = await box("box");
  assert.ok(one);
  config({ box: one });
  one.script("/start", null, () => new Promise<never>(() => undefined));
  const tasks = ["t1", "t2"].map((id) => ({ id, limit: null, task: { target: "box/cli:stub", text: "x", report: false, folder: null, model: null, effort: null } }));
  const batch = core.startBatch(me, { run: "r", timeout: 60, most: 1, tasks });
  await until("the second one has gone out", () => one.asked("/start").length === 2);
  const single = core.startFar(me, "box/cli:stub", () => task());
  await until("one more has gone out", () => one.asked("/start").length === 3);
  let isOver = false;
  const end = core.stopAgents().then(() => (isOver = true));
  await clock.advance(STOP_MS);
  await until("it has ended, and no more time has passed", () => isOver);
  await end;
  const why = ["no answer from node", "paihuo is stopping; the task may be running all the same: /sessions shows it"];
  assert.deepEqual(rowsIn(await batch).map(({ status, result, error, stderr }) => [status, result, error, stderr]), [["ok", "fine", undefined, undefined], ["failed", `FAIL ${why[0]}`, ...why]]);
  assert.deepEqual(await single, { status: 504, body: { error: why[0], node: "box", stderr: why[1] } });
  await until("nobody asks any more", () => one.open === 0);
});
