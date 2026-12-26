/** Which agent gets a task, and the batch of one task. What a command does with it is in cli.test.ts. */

import assert from "node:assert/strict";
import { chmodSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import type { Answer, BatchQuestion, Caller, StartQuestion } from "../src/core/core.ts";
import { Float } from "../src/os/json.ts";
import { cliVectors, shell, talker, writeTargets } from "./cli-help.ts";
import { installation } from "./core-help.ts";
import { until } from "./help.ts";

const me: Caller = { hop: false, may: "all", gone: new AbortController().signal };
const TASK: StartQuestion = { target: "cli:echo", text: "x", report: false, run: null, folder: null, model: null, effort: null };
const later = (what: string): Answer => ({ status: 501, body: { error: `${what} is not in the TypeScript version of paihuo yet` } });

async function begun(t: TestContext, sessions: object = {}) {
  const place = installation(t, { sessions });
  const { folder, say } = place;
  const home = join(folder, "home");
  mkdirSync(home);
  writeTargets(folder, [
    shell("echo", 'echo "RESULT: $1"'),
    shell("fail", "echo no >&2; exit 3"),
    shell("waits", 'while [ ! -e ../go ]; do sleep 0.05; done; echo "RESULT: $1"'),
    talker("talks", 'echo "RESULT: $3"'),
  ]);
  const config = (name: string, rows: unknown): void => writeFileSync(join(folder, name), JSON.stringify(rows));
  config("acp-targets.json", [{ name: "mock", cmd: "x", permission: "work" }]);
  config("a2a-targets.json", [{ name: "far", url: "http://127.0.0.1:1/" }]);
  config("nodes.json", [{ name: "box", url: "http://127.0.0.1:1/", token_file: "x" }]);
  config("plugins.json", [{ name: "echo", permission: "work" }]);
  const core = await Core.prepare({ folder, home, keepDays: 0, say, environment: process.env });
  await core.begin();
  t.after(() => core.stopAgents().then(() => core.end()));
  const batch = (task: Partial<StartQuestion>, more: Partial<BatchQuestion> = {}): Promise<Answer> => {
    return core.startBatch(me, { id: "t1", task: { ...TASK, ...task }, timeout: 20, most: 4, ...more });
  };
  return { ...place, core, home, batch, start: (task: Partial<StartQuestion>) => core.start(me, { ...TASK, ...task }) };
}

test("what has its own step says so, and what is not there is refused", async (t) => {
  const { core, start, home } = await begun(t, { "acp-1": { kind: "acp" }, "a2a-1": { kind: "a2a" }, "box/cli-1": { node: "box" } });
  assert.deepEqual(await start({ target: "acp:mock" }), later("/start for acp: targets"));
  assert.deepEqual(await start({ target: "a2a:far" }), later("/start for a2a: targets"));
  assert.deepEqual(await start({ target: "box/cli:x" }), later("/start on another machine"));
  assert.deepEqual(await start({ target: "echo:one" }), later("/start for plugins"));
  for (const kind of ["acp", "a2a", "cli", "grokbot", "gemini", "doubao"]) {
    assert.deepEqual(await start({ target: `${kind}:none` }), { status: 400, body: { error: `unknown ${kind} target` } });
  }
  for (const [sid, kind] of [["acp-1", "acp"], ["a2a-1", "a2a"]] as const) {
    assert.deepEqual(await core.send(me, { sid, text: "x" }), later(`/send for ${kind}: sessions`));
    assert.deepEqual(await core.stop(me, sid), later(`/stop for ${kind}: sessions`));
  }
  const gone = { status: 410, body: { error: "node is gone" } };
  assert.deepEqual([await core.send(me, { sid: "box/cli-1", text: "x" }), await core.stop(me, " box/cli-1 ")], [gone, gone]);
  // Without Vibe Island as in Python. If it is there, nobody may think that it has failed.
  assert.equal((await start({ target: "claude" })).body["exit_code"], 127);
  mkdirSync(join(home, ".vibe-island/bin"), { recursive: true });
  writeFileSync(join(home, ".vibe-island/bin/island"), "");
  chmodSync(join(home, ".vibe-island/bin/island"), 0o755);
  assert.deepEqual(await start({ target: "claude" }), later("/start for Vibe Island"));
  assert.deepEqual([await core.send(me, { sid: "none", text: "x" }), await core.stop(me, "none")], ["/send", "/stop"].map((what) => later(`${what} for Vibe Island`)));
});

test("a task that names what its target cannot use is told so, if it has begun", async (t) => {
  const { core, start } = await begun(t);
  const { body } = await start({ model: "m", effort: "high", report: true });
  assert.deepEqual(body["ignored"], ["model", "effort"]);
  const sid = String(body["sid"]);
  await core.wait(me, { sid, timeout: 20 });
  const shown = await core.show(me, { sid, limit: null, offset: 0, extract: "" });
  assert.ok(String(shown.body["stdout"]).includes(cliVectors.words.REPORT_SUFFIX));
  assert.deepEqual((await start({ target: "cli:none", model: "m" })).body, { error: "unknown cli target" });
});

test("no agent gets a token, also if the file that names it has changed since", async (t) => {
  const { folder, say } = installation(t, null);
  writeTargets(folder, [shell("env", "env")]);
  const [nodes, environment] = [join(folder, "nodes.json"), { PATH: process.env["PATH"], BOX_KEY: "secret", KEPT: "yes" }];
  writeFileSync(nodes, '[{"name": "box", "token_env": "BOX_KEY"}]');
  const core = await Core.prepare({ folder, home: "/nonexistent", keepDays: 0, say, environment });
  await core.begin();
  t.after(() => core.end());
  writeFileSync(nodes, "[");
  const { sid } = (await core.start(me, { ...TASK, target: "cli:env" })).body;
  await core.wait(me, { sid: String(sid), timeout: 20 });
  const shown = String((await core.show(me, { sid: String(sid), limit: null, offset: 0, extract: "" })).body["stdout"]);
  assert.ok(shown.includes("KEPT=yes") && !shown.includes("secret"), shown);
});

test("a batch of one task answers in the form of a batch", async (t) => {
  const { batch, core, folder } = await begun(t);
  const { status, body } = await batch({ run: "r", model: "m" });
  const { sid, duration_sec: spent, attention, ...row } = (body["sessions"] as Record<string, unknown>[])[0] ?? {};
  assert.deepEqual([status, typeof sid, spent instanceof Float, attention], [200, "string", true, undefined]);
  const right = { id: "t1", target: "cli:echo", activity: "done", status: "ok", result: "x", process_exit_code: 0, ignored: ["model"] };
  assert.deepEqual(row, right);
  assert.deepEqual([body["run"], body["timed_out"], body["summary"]], ["r", false, "1/1 ok\n- [ok] t1 (cli:echo): x"]);
  assert.deepEqual(await batch({ run: "r" }), { status: 409, body: { error: "run already exists" } });
  const both = await Promise.all([batch({ run: "s" }), batch({ run: "s" })]);
  assert.deepEqual(both.map((answer) => answer.status), [200, 409]);

  // One that cannot even start has failed, and that is no reason to refuse the call.
  const none = (await batch({ target: "cli:none" })).body;
  assert.match(String(none["run"]), /^run-[0-9a-f]{12}$/);
  assert.deepEqual((none["sessions"] as { sid: unknown; error: unknown; result: unknown }[]).map(({ sid, error, result }) => [sid, error, result]), [
    [null, "unknown cli target", "FAIL unknown cli target"],
  ]);
  const island = (await batch({ target: "claude" }, { timeout: null })).body["tasks"] as { status: string; error: string }[];
  assert.match(`${island[0]?.status} ${island[0]?.error}`, /^failed \[Errno 2\] No such file/);

  // While it runs, and when all places are taken.
  const waits = await batch({ target: "cli:waits", run: "w" }, { timeout: 1 });
  assert.deepEqual([waits.body["timed_out"], waits.body["summary"]], [true, "0/1 ok, 1 running\n- [running] t1 (cli:waits): running"]);
  const quiet = await batch({ target: "cli:waits" }, { timeout: null, most: 2 });
  const [task] = quiet.body["tasks"] as Record<string, unknown>[];
  assert.deepEqual([quiet.body["max_concurrent"], task?.["status"]], [2, "running"]);
  assert.match(String(task?.["sid"]), /^cli-/);
  for (let n = 0; n < 2; n += 1) await batch({ target: "cli:waits" }, { timeout: null });
  assert.deepEqual(await batch({}), { status: 429, body: { error: "cli concurrency limit" } });
  writeFileSync(join(folder, "go"), "");
  await until("they are over", async () => (await core.wait(me, { run: "w", timeout: 5, summary: true })).body["timed_out"] === false);
});

test("a batch is remembered as it has ended, also if nothing of it could start", async (t) => {
  const { batch, core, folder } = await begun(t);
  const wait = async (run: string, summary: boolean | null = null, timeout = 20) => (await core.wait(me, { run, timeout, summary })).body;
  const { body } = await batch({ target: "cli:talks", run: "r", text: "one" }, { most: 3 });
  assert.deepEqual(await wait("r"), body); // Without a word about a summary it has one, unlike other runs.
  const { counts, summary, ...bare } = body;
  assert.deepEqual([await wait("r", false), counts !== undefined, summary], [bare, true, "1/1 ok\n- [ok] t1 (cli:talks): one"]);
  // Another turn of its session is none of the batch, and neither is a task that takes its label later.
  const { sid } = (body["sessions"] as { sid: string }[])[0] ?? { sid: "" };
  assert.equal((await core.send(me, { sid, text: "two" })).status, 200);
  assert.equal((await core.start(me, { ...TASK, run: "r" })).status, 200);
  assert.deepEqual([await wait("r"), (await core.wait(me, { sid, timeout: 20 })).body["activity"]], [body, "done"]);
  assert.deepEqual(await wait("r"), body);

  const failed = (await batch({ target: "cli:none", run: "none" })).body;
  assert.deepEqual(await wait("none"), failed);
  assert.deepEqual(await batch({ run: "none" }), { status: 409, body: { error: "run already exists" } });

  // Also if nobody has asked for it before the session goes on.
  const quiet = (await batch({ target: "cli:talks", run: "q", text: "one" }, { timeout: null })).body["tasks"] as { sid: string }[];
  const other = quiet[0]?.sid ?? "";
  await core.wait(me, { sid: other, timeout: 20 });
  await core.send(me, { sid: other, text: "two" });
  assert.equal((await wait("q"))["summary"], "1/1 ok\n- [ok] t1 (cli:talks): one");

  await batch({ target: "cli:waits", run: "w", text: "one" }, { timeout: null });
  const running = await wait("w", null, 1);
  assert.deepEqual([running["timed_out"], running["summary"]], [true, "0/1 ok, 1 running\n- [running] t1 (cli:waits): running"]);
  writeFileSync(join(folder, "go"), "");
  assert.equal((await wait("w"))["summary"], "1/1 ok\n- [ok] t1 (cli:waits): one");
});

test("whoever waits for a batch when paihuo ends is told so", async (t) => {
  const { batch, core, folder } = await begun(t);
  const waiting = batch({ target: "cli:waits", run: "w" });
  await until("it runs", async () => (await core.wait(me, { run: "w", timeout: 1, summary: null })).status === 200);
  core.giveUp();
  assert.deepEqual(await waiting, { status: 503, body: { error: "paihuo is stopping" } });
  writeFileSync(join(folder, "go"), "");
});

test("the last 64 batches are remembered, and one that still runs is not forgotten", async (t) => {
  const { batch, core, folder } = await begun(t);
  const ids = async (run: string): Promise<unknown[]> => {
    const { status, body } = await core.wait(me, { run, timeout: 1, summary: null });
    return status === 200 ? (body["sessions"] as { id?: string }[]).map(({ id }) => id) : [status];
  };
  await batch({ target: "cli:waits", run: "runs" }, { timeout: null });
  await batch({ target: "cli:none", run: "first" });
  await batch({ run: "echo" });
  for (let n = 3; n < 64; n += 1) await batch({ target: "cli:none", run: `n-${n}` }, { timeout: null });
  assert.deepEqual([await ids("runs"), await ids("first"), await ids("echo")], [["t1"], ["t1"], ["t1"]]);
  for (const run of ["n-64", "n-65"]) await batch({ target: "cli:none", run });
  // After that a label stands for the sessions that were started, as after a restart.
  assert.deepEqual([await ids("runs"), await ids("first"), await ids("echo"), await ids("n-3")], [["t1"], [404], [undefined], ["t1"]]);
  assert.equal((await batch({ run: "echo" })).status, 409);
  assert.equal((await batch({ run: "first" })).status, 200);
  writeFileSync(join(folder, "go"), "");
});

test("whoever may not do everything may do none of it", async (t) => {
  const { core } = await begun(t);
  const inbox: Caller = { ...me, may: { inbox: "x" } };
  const answers = await Promise.all([
    core.start(inbox, TASK), core.send(inbox, { sid: "cli-1", text: "x" }), core.stop(inbox, "cli-1"),
    core.startBatch(inbox, { id: "t1", task: TASK, timeout: null, most: 4 }),
  ]);
  assert.deepEqual(answers.map(({ status }) => status), [403, 403, 403, 403]);
});
