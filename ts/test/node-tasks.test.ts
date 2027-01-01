/** Tasks of a batch that run on other machines. All else about batches is in batch.test.ts. */

import assert from "node:assert/strict";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import type { Answer, Caller } from "../src/core/answer.ts";
import { Batches, startBatch, waitForBatch } from "../src/core/batches.ts";
import type { BatchQuestion } from "../src/core/batches.ts";
import { ControlPlane } from "../src/core/control-plane.ts";
import { Island } from "../src/core/island.ts";
import { Messages } from "../src/core/messages.ts";
import { failed, isRefused } from "../src/core/node-answers.ts";
import type { Told } from "../src/core/node-answers.ts";
import type { StartQuestion } from "../src/core/tasks.ts";
import { HandClock } from "../src/os/clock.ts";
import { Float, writeJson } from "../src/os/json.ts";
import { Raw } from "./a2a-help.ts";
import { until, usedMemory } from "./help.ts";
import { HandCommand } from "./island-help.ts";
import { Box, farRunner, me, said } from "./node-help.ts";
import type { FarOptions } from "./node-help.ts";

const TASK = { target: "box/cli:stub", text: "x", report: false, folder: null, model: null, effort: null };
type Task = Partial<StartQuestion> & { readonly limit?: number };
type Row = Readonly<Record<string, unknown>>;

async function begun(t: TestContext, options: FarOptions & { control?: ControlPlane } = {}) {
  const { control = new ControlPlane(), ...farOptions } = options;
  const runner = await farRunner(t, { ...farOptions, pace: { retryMs: 50, ...farOptions.pace } });
  const { store, far, nodes, parts } = runner;
  const box = await Box.listening(t);
  runner.config({ box });
  const batches = new Batches();
  const none = (): never => assert.fail("a task has gone elsewhere");
  // Only nodes get tasks here.
  const others = { acp: none, cli: none, a2a: none, plugins: { find: async () => undefined }, queue: parts.queue } as unknown as Pick<Parameters<typeof startBatch>[0], "acp" | "cli" | "a2a" | "plugins" | "queue">;
  const all = { ...others, store, far, nodes, batches, clock: parts.clock, say: parts.say, ending: parts.ending, island: new Island(new HandCommand(), parts.clock), control };
  t.after(() => batches.end("test over"));
  const batch = (tasks: readonly Task[], more: Partial<BatchQuestion> = {}, caller: Caller = me): Promise<Answer> => {
    return startBatch(all, caller, { run: "r", most: 4, timeout: 60, tasks: tasks.map(({ limit = null, ...task }, n) => ({ id: `t${n + 1}`, limit, task: { ...TASK, ...task } })), ...more });
  };
  const wait = (timeout = 60, run = "r"): Promise<Answer> => {
    return waitForBatch(all, me, batches.get(run) ?? assert.fail("there is no batch"), { run, timeout, summary: null });
  };
  return { ...runner, box, batches, batch, wait, control };
}

function rowsOf({ status, body }: Answer): Row[] {
  assert.equal(status, 200, writeJson(body));
  return (body["sessions"] ?? body["tasks"]) as Row[];
}
/** The status, the sid and the conclusion of each row. */
const told = (answer: Answer): unknown[] => rowsOf(answer).map(({ status, sid, result }) => [status, sid, result]);

describe("a batch with tasks for nodes", () => {
  // It comes first, so that nothing of the other tests goes meanwhile and hides what stays here.
  test("the rows do not keep the long answers in memory that they were cut out of", async (t) => {
    const { box, batch } = await begun(t);
    let count = 0;
    const words = (): string => `${(count += 1)} ${"ab ".repeat(500_000)}`;
    box.script("/show", async () => ({ exit_code: 0, found: true, result: words() }));
    box.script("/start", null, null, async () => said(500, { error: "x", stderr: words() }));
    const before = usedMemory();
    const rows = rowsOf(await batch(Array(10).fill({}), { most: 2 }));
    assert.deepEqual(rows.map(({ status }) => status), [...Array<string>(2).fill("ok"), ...Array<string>(8).fill("failed")]);
    await until("less than 3 of 15 MB are left", () => usedMemory() - before < 3_000_000);
  });

  test("gives each its own row, and the node hears only of the task", async (t) => {
    const { box, batch, store, config } = await begun(t);
    const off = { url: "http://127.0.0.1:1", token_file: "none" };
    config({ box, off });
    box.script("/start", { exit_code: 0, sid: "cli-stub-1", ignored: ["model"] }, null, said(400, { error: "text required", stderr: "s" }), { exit_code: 1, stderr: "no such\n agent" });
    box.change("cli-stub-1", { result: "one  two" });
    const answer = await batch([{ text: "a", model: "m", folder: "~/x", report: true }, { text: "b" }, { text: "c" }, { text: "d" }, { target: "off/cli:x" }], { most: 1 });
    const over = { activity: "done", duration_sec: 1.5, process_exit_code: 0 };
    const none = { activity: "failed", status: "failed", duration_sec: null, process_exit_code: null };
    assert.deepEqual(JSON.parse(writeJson(answer.body["sessions"] ?? null)), [
      { id: "t1", sid: "box/cli-stub-1", target: "box/cli:stub", status: "ok", result: "one two", ...over, ignored: ["model"] },
      { id: "t2", sid: "box/cli-stub-2", target: "box/cli:stub", status: "ok", result: "fine", ...over },
      { id: "t3", sid: null, target: "box/cli:stub", ...none, result: "FAIL text required", error: "text required", stderr: "s" },
      { id: "t4", sid: null, target: "box/cli:stub", ...none, result: "FAIL no such agent", error: "no such agent", stderr: "no such\n agent" },
      { id: "t5", sid: null, target: "off/cli:x", ...none, result: "FAIL node unreachable", error: "node unreachable", stderr: "token_file cannot be read: No such file or directory" },
    ]);
    const { body: first } = box.heard.find(({ path }) => path === "/start") ?? assert.fail();
    assert.equal(first, '{"text": "a", "report": true, "folder": "~/x", "model": "m", "target": "cli:stub"}');
    assert.deepEqual(box.asked("/start").slice(1).map(({ text }) => text), ["b", "c", "d"]);
    assert.ok(!JSON.stringify(box.heard).includes('\\"run\\"'));
    assert.deepEqual(store.run("r"), ["box/cli-stub-1", "box/cli-stub-2"]);
  });

  test("a task that the node refuses has no session, whatever the refusal names", async (t) => {
    const { box, batch } = await begun(t);
    box.change("cli-old");
    const refused = (status: number, error: string): Raw => said(status, { error, sid: "cli-old" });
    box.script("/start", refused(409, "key was used for another task"), refused(500, "x"), refused(429, "cli concurrency limit"));
    const why = ["key was used for another task", "x", "concurrency limit timeout: cli concurrency limit"].map((error) => `FAIL ${error}`);
    assert.deepEqual(told(await batch([{}, {}, { limit: 1 }], { most: 1 })), [["failed", null, why[0]], ["failed", null, why[1]], ["timed_out", null, why[2]]]);
    assert.deepEqual([...new Set(box.heard.map(({ path }) => path))], ["/start"]); // Nobody waits for that session, and nobody stops it.
  });

  test("a reason that is no text is told as Python writes it, and none is long", async (t) => {
    const { box, batch } = await begun(t);
    box.script("/start", { exit_code: 1, stdout: { sid: ["x", 1.5, null] } }, said(400, { error: ["a  b", true], stderr: { b: 0 } }), { error: " " }, said(500, { error: "x", stderr: "s".repeat(9000) }), { sid: "cli-stub-1" });
    box.script("/wait", said(410, { error: { a: 1 }, stderr: "w".repeat(9000) }));
    const rows = rowsOf(await batch([{}, {}, {}, {}, {}], { most: 1 }));
    assert.deepEqual(rows.map(({ error }) => error), ["{'sid': ['x', 1.5, None]}", "['a b', True]", "failed", "x", "{'a': 1}"]);
    assert.deepEqual(rows.map(({ stderr }) => stderr), [undefined, "{'b': 0}", undefined, "s".repeat(6000), "w".repeat(6000)]);
  });

  test("goes out as a whole at once, however long the node takes for an answer", async (t) => {
    // No time passes, so whoever waited for the one before would wait for ever.
    const { box, batch } = await begun(t, { clock: new HandClock() });
    const go = Promise.withResolvers<null>();
    box.script("/start", () => go.promise);
    const all = batch(Array(8).fill({}), { most: 8 });
    await until("all eight have gone out", () => box.asked("/start").length === 8);
    go.resolve(null);
    assert.deepEqual(rowsOf(await all).map(({ status }) => status), Array(8).fill("ok"));
  });

  test("429 retry waits while paused and sends no extra /start until unpaused", async (t) => {
    const { box, batch, control } = await begun(t);
    const full = said(429, { error: "cli concurrency limit" });
    box.script("/start", full);
    const run = batch([{ limit: 10 }], { run: "pause-retry" });
    await until("first /start", () => box.asked("/start").length >= 1);
    control.setPaused(true);
    await new Promise((resolve) => setTimeout(resolve, 200));
    assert.equal(box.asked("/start").length, 1);
    box.script("/start", null);
    control.setPaused(false);
    assert.deepEqual(told(await run), [["ok", "box/cli-stub-1", "fine"]]);
    assert.ok(box.asked("/start").length >= 2);
  });

  test("429 retry delay ends promptly on pause and paused time does not eat slot-wait budget", async (t) => {
    const clock = new HandClock();
    const { box, batch, control } = await begun(t, { clock, pace: { retryMs: 1000 } });
    const full = said(429, { error: "cli concurrency limit" });
    box.script("/start", full, null);
    const run = batch([{ limit: 2 }], { run: "pause-budget" });
    await until("first /start", () => box.asked("/start").length >= 1);
    control.setPaused(true);
    await clock.advance(1500);
    assert.equal(box.asked("/start").length, 1);
    control.setPaused(false);
    await clock.advance(1000);
    assert.deepEqual(told(await run), [["ok", "box/cli-stub-1", "fine"]]);
    assert.equal(box.asked("/start").length, 2);
  });

  test("asks again if there is no free place, for as long as a task may stand in line", async (t) => {
    const { box, batch } = await begun(t);
    const full = said(429, { error: "cli concurrency limit" });
    box.script("/start", full, full, full, null);
    assert.deepEqual(told(await batch([{}])), [["ok", "box/cli-stub-1", "fine"]]);
    assert.equal(box.asked("/start").length, 4);
    box.script("/start", full);
    const late = "FAIL concurrency limit timeout: cli concurrency limit";
    assert.deepEqual(told(await batch([{ limit: 1 }], { run: "two" })), [["timed_out", null, late]]);
    assert.ok(box.asked("/start").length > 6);
    // But never if it may run already.
    box.heard.length = 0;
    box.script("/start", new Raw(), null);
    assert.deepEqual(told(await batch([{}], { run: "lost" })), [["failed", null, "FAIL no answer from node"]]);
    assert.equal(box.asked("/start").length, 1);
  });

  test("ends a task whose time is up, and not before the node has done that", async (t) => {
    const { box, batch, wait } = await begun(t);
    for (const n of [1, 2]) box.change(`cli-stub-${n}`, { activity: "processing", attention: "question" });
    const go = Promise.withResolvers<null>();
    box.script("/start", async ({ body }) => ({ sid: (JSON.parse(body) as { text: string }).text })).script("/stop", async () => go.promise);
    await batch([{ text: "cli-stub-1", limit: 1 }, { text: "cli-stub-2", limit: 60 }], { timeout: null });
    await until("it is asked to stop", () => box.asked("/stop").length === 1);
    const early = rowsOf(await wait(0)).map((row) => [row["status"], row["activity"], row["attention"], row["duration_sec"] instanceof Float]);
    assert.deepEqual(early, [["running", "processing", "question", true], ["running", "processing", undefined, true]]); // Of the second one the node has said nothing yet.
    go.resolve(null);
    await until("the first one is over", async () => rowsOf(await wait(0))[0]?.["status"] !== "running");
    box.change("cli-stub-2", { activity: "waiting_for_input", attention: "", result: "" });
    const rows = rowsOf(await wait());
    assert.deepEqual(rows.map((row) => [row["status"], row["activity"], row["error"], row["result"]]), [["timed_out", "failed", "task timeout after 1s", "FAIL task timeout after 1s"], ["ok", "waiting_for_input", undefined, ""]]);
    assert.deepEqual(box.asked("/stop"), [{ sid: "cli-stub-1" }]);
  });

  test("bears with a node that is away for a moment, but not for ever", async (t) => {
    const { box, batch, config } = await begun(t);
    box.script("/start", { sid: "cli-stub-1" });
    box.change("cli-stub-1");
    box.script("/wait", new Raw(), new Raw(502, "<html>"), said(500, { error: "sessions failed" }), said(504, { error: "timeout" }), null);
    assert.deepEqual(told(await batch([{}])), [["ok", "box/cli-stub-1", "fine"]]);
    for (const [run, reply, error] of [["gone", said(410, { error: "x\ny" }), "x y"], ["refused", said(401, {}), "node refused the key"], ["odd", said(400, {}), "HTTP 400"], ["empty", {}, "invalid answer from node"]] as const) {
      box.script("/wait", reply);
      assert.deepEqual(told(await batch([{}], { run })), [["failed", "box/cli-stub-1", `FAIL ${error}`]], run);
    }
    box.script("/wait", said(404, { error: "sid not found" }));
    box.heard.length = 0;
    const [missing] = rowsOf(await batch([{}], { run: "missing" }));
    // Only of a session of Vibe Island the node may hear later.
    assert.deepEqual([missing?.["activity"], missing?.["result"], box.asked("/wait").length], ["missing", "FAIL sid not found", 1]);
    box.script("/start", async () => (config({}), { sid: "cli-stub-1" }));
    assert.deepEqual(told(await batch([{}], { run: "forgotten" })), [["failed", "box/cli-stub-1", "FAIL node is gone"]]);

    const other = await begun(t, { pace: { patienceMs: 400, missingMs: 400 } });
    // Only trouble in a row counts. Between these there is a good answer each time, and that takes its time.
    const goesOn = async (): Promise<object> => (await new Promise((resolve) => setTimeout(resolve, 300)), { activity: "processing", timed_out: true });
    for (const [sid, trouble] of [["cli-stub-1", new Raw()], ["isl-1", said(404, { error: "sid not found" })]] as const) {
      other.box.change(sid);
      other.box.script("/start", { sid }).script("/wait", trouble, goesOn, trouble, goesOn, trouble, goesOn, trouble, null);
      assert.deepEqual(told(await other.batch([{}], { run: sid })), [["ok", `box/${sid}`, "fine"]]);
    }
    other.box.script("/start", { sid: "cli-stub-1" }).script("/wait", new Raw());
    const [lost] = rowsOf(await other.batch([{}]));
    assert.deepEqual([lost?.["status"], lost?.["error"], lost?.["duration_sec"] instanceof Float], ["failed", "no answer from node", true]);
    other.box.script("/wait", said(500, { stderr: "trace" }));
    const [broken] = rowsOf(await other.batch([{}], { run: "broken" }));
    assert.deepEqual([broken?.["error"], broken?.["stderr"]], ["no answer from node", "trace"]);
    assert.ok(other.box.asked("/wait").length > 4);
  });

  test("a conclusion that did not come is asked for with every later wait", async (t) => {
    const { box, batch, wait } = await begun(t, { pace: { fetchMs: 1000 } });
    box.script("/show", new Raw());
    const [row] = rowsOf(await batch([{ model: "m" }]));
    const why = "the turn is over, but its conclusion could not be fetched: wait again, or use show with extract=result (no answer from node)";
    assert.deepEqual([row?.["status"], row?.["activity"], row?.["result"], row?.["error"]], ["failed", "done", "", why]);
    assert.equal(rowsOf(await wait(1))[0]?.["error"], why);
    // Neither a session that is gone there nor a turn that has not ended says how this one went.
    box.script("/wait", said(404, { error: "sid not found" }), { activity: "processing", timed_out: true });
    for (const _ of [1, 2]) assert.equal(rowsOf(await wait(1))[0]?.["error"], why);
    box.script("/wait", null).script("/show", null);
    const over = await wait();
    assert.deepEqual([told(over), rowsOf(over)[0]?.["error"], over.body["timed_out"]], [[["ok", "box/cli-stub-1", "fine"]], undefined, false]);
    const asked = box.heard.length;
    // From now on it stays, whatever becomes of the session.
    box.change("cli-stub-1", { result: "later" });
    assert.deepEqual([await wait(), box.heard.length], [over, asked]);
  });

  test("but not after another message: then it is that of a later turn", async (t) => {
    const { box, batch, wait, far } = await begun(t, { pace: { fetchMs: 1000 } });
    const send = async (sid: string): Promise<unknown> => far.post(me, "/send", sid, new Map([["text", "more"]]));
    // What the node has refused has changed nothing. After all else nobody knows.
    const cases = { "it has begun": [{ exit_code: 0 }, false], "the answer is lost": [new Raw(), false], "it has failed": [said(500, { error: "x" }), false], "it is refused": [said(409, { error: "session is working" }), true], "the key is wrong": [said(401, {}), true] } as const;
    for (const [run, [reply, isKept]] of Object.entries(cases)) {
      box.script("/show", new Raw()).script("/send", reply);
      const [row] = rowsOf(await batch([{}], { run }));
      await send(String(row?.["sid"]).slice(0, -1)); // The node may know a session by the beginning of its name.
      box.script("/show", null);
      const asked = box.heard.length;
      const [later] = rowsOf(await wait(60, run));
      assert.deepEqual([later?.["status"], later?.["result"], later?.["error"], box.heard.length > asked], isKept ? ["ok", "fine", undefined, true] : ["failed", "", row?.["error"], false], run);
    }
  });

  test("and not either if that has gone out while the batch still asks for it", async (t) => {
    // Whatever the node says then may be said of the later turn. Only a message that it refuses has begun none.
    for (const [run, reply] of [["lost", new Raw()], ["none", { exit_code: 0, found: false, result: "" }], ["found", null], ["refused", null]] as const) {
      const { box, batch, far } = await begun(t);
      box.script("/send", run === "refused" ? said(409, { error: "session is working" }) : null);
      box.script("/show", async () => (await far.post(me, "/send", "box/cli-stub-1", new Map([["text", "more"]])), reply), null);
      const [row] = rowsOf(await batch([{}], { run }));
      const isThere = run === "refused";
      assert.deepEqual([row?.["status"], row?.["result"], box.asked("/show").length], [isThere ? "ok" : "failed", isThere ? "fine" : "", 1], run);
      assert.match(String(row?.["error"]), isThere ? /^undefined$/ : /\(another message has gone into the session\)$/, run);
    }
  });

  test("a message counts from the moment it goes out, unless the node has surely not taken it", async () => {
    const node = { name: "box", url: "http://127.0.0.1:9", tokenEnv: null, tokenFile: "x", allowHttp: false };
    const [messages, sid] = [new Messages(), "box/cli-1"];
    const answer = (status: number): Told => ({ status, said: new Map(), isFromNode: true, again: false });
    const [isLater, one, two] = [messages.since(sid), Promise.withResolvers<Told>(), Promise.withResolvers<Told>()];
    const sent = [one, two].map(({ promise }) => messages.sent(sid, () => promise, isRefused));
    assert.deepEqual([isLater(), messages.since("box/cli-2")()], [true, false]);
    // The refusal of the first one comes last, and says nothing about the second one.
    two.resolve(answer(200));
    await sent[1];
    one.resolve(answer(409));
    await sent[0];
    assert.deepEqual([isLater(), messages.since(sid)()], [true, false]);
    const isEven = messages.since(sid);
    await messages.sent(sid, async () => failed(node, 502, "node unreachable", "", true), isRefused);
    assert.equal(isEven(), false);
    // Of two that are on their way together, both are refused, in either order.
    for (const order of [[0, 1], [1, 0]]) {
      const isOn = messages.since(sid);
      const answers = order.map(() => Promise.withResolvers<Told>());
      const both = answers.map(({ promise }) => messages.sent(sid, () => promise, isRefused));
      for (const n of order) {
        assert.equal(isOn(), true);
        answers[n]?.resolve(answer(409));
        await both[n];
      }
      assert.equal(isOn(), false, String(order));
    }
  });

  test("does not wait for them when paihuo ends", async (t) => {
    const { box, batch, batches, wait, far } = await begun(t);
    box.change("cli-stub-1", { activity: "processing" });
    box.script("/start", { sid: "cli-stub-1" }, said(429, { error: "cli concurrency limit" }));
    await batch([{}, {}, {}], { most: 2, timeout: null });
    await until("one runs, and one is in line", async () => rowsOf(await wait(0))[0]?.["status"] === "running" && box.asked("/start").length > 2);
    const waits = wait();
    await Promise.all([batches.end("paihuo stopped"), far.close()]);
    assert.deepEqual(told(await waits), [["failed", "box/cli-stub-1", "FAIL paihuo stopped"], ["failed", null, "FAIL paihuo stopped"], ["failed", null, "FAIL paihuo stopped"]]);
    assert.deepEqual(box.asked("/stop"), []); // It goes on there, and /sessions of that machine shows it.
    await until("nobody is asked any more", () => box.open === 0);
  });
});
