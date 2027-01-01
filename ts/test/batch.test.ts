/** Several tasks in one call. What such a call may ask for is in questions.test.ts, and who gets a place in places.test.ts. */

import assert from "node:assert/strict";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { Batch } from "../src/core/batch.ts";
import type { BatchParts } from "../src/core/batch.ts";
import { ControlPlane } from "../src/core/control-plane.ts";
import { Core } from "../src/core/core.ts";
import type { Answer, BatchQuestion, Caller, StartQuestion } from "../src/core/core.ts";
import type { Line } from "../src/core/places.ts";
import type { StoreParts } from "../src/core/store.ts";
import { HandClock } from "../src/os/clock.ts";
import { replaceFile } from "../src/os/files.ts";
import { Float } from "../src/os/json.ts";
import { HANGS, writeSpeakers } from "./acp-help.ts";
import { shell, talker, writeTargets } from "./cli-help.ts";
import { installation } from "./core-help.ts";
import { until } from "./help.ts";
import { full, handStore } from "./store-help.ts";

const me: Caller = { hop: false, may: "all", gone: new AbortController().signal };
const TASK: StartQuestion = { target: "cli:echo", text: "x", report: false, run: null, folder: null, model: null, effort: null };
/** They have an end of their own, because a test run may be killed. */
const WAITS = 'n=0; while [ ! -e ../go ] && [ $n -lt 1200 ]; do sleep 0.05; n=$((n+1)); done; echo "RESULT: $1"';
const THREE = 'n=0; while [ "$(grep -c + ../log)" -lt 3 ] && [ $n -lt 1200 ]; do sleep 0.02; n=$((n+1)); done';
const NONE = { ok: 0, failed: 0, timed_out: 0, running: 0, queued: 0 };

type Row = Record<string, unknown>;
type Task = Partial<StartQuestion> & { readonly id?: string; readonly limit?: number };

function rowsIn({ status, body }: Answer): Row[] {
  assert.equal(status, 200, JSON.stringify(body));
  return (body["sessions"] ?? body["tasks"]) as Row[];
}
/** The states of the rows, and what they say. */
const states = (answer: Answer): unknown[] => rowsIn(answer).map(({ status }) => status);
const results = (answer: Answer): unknown[] => rowsIn(answer).map(({ result }) => result);

async function begun(t: TestContext, parts: StoreParts = {}) {
  // Before the folder goes, or what paihuo writes at its end would bring it back.
  const cores: Core[] = [];
  t.after(async () => {
    let isOver = false;
    const end = Promise.all(cores.map((core) => core.stopAgents().then(() => core.end()))).finally(() => (isOver = true));
    // A clock that stands still would let it wait for ever.
    while (!isOver) await (parts.clock instanceof HandClock ? parts.clock.advance(100) : end);
    await end;
  });
  const place = installation(t, null);
  const { folder, say } = place;
  writeTargets(folder, [
    shell("echo", 'echo "RESULT: $1"'),
    shell("fail", "echo no >&2; exit 3"),
    shell("waits", WAITS),
    // It says that it was asked to end, and goes on. Two seconds later it is killed.
    shell("stubborn", "trap 'echo $$ > ../asked' TERM; n=0; while [ $n -lt 300 ]; do sleep 0.1; n=$((n+1)); done"),
    // The first ones wait until three have begun, however long that takes.
    shell("counts", `echo "+" >> ../log; ${THREE}; sleep 0.05; echo "-" >> ../log; echo "RESULT: $1"`),
    talker("talks", 'if [ "$3" = hang ]; then sleep 30; fi; echo "RESULT: $3"'),
  ]);
  writeSpeakers(folder, {
    answers: 'open; say "RESULT: fine"; over; hear; say "RESULT: later"; over; hear',
    fails: 'open; error 1 "no credit"; hear',
    waits: 'open; while [ ! -e ../go ]; do sleep 0.02; done; say "RESULT: waited"; over; hear',
    hangs: HANGS,
    broken: 'echo "no login" >&2; exit 2',
  });
  writeFileSync(join(folder, "a2a-targets.json"), JSON.stringify([{ name: "far", url: "http://127.0.0.1:1/" }]));
  const core = await Core.prepare({ folder, home: "/nonexistent", keepDays: 0, say, environment: process.env, ...parts });
  cores.push(core);
  await core.begin();
  const batch = (tasks: readonly Task[], more: Partial<BatchQuestion> = {}): Promise<Answer> => {
    const all = tasks.map(({ id, limit = null, ...task }, n) => ({ id: id ?? `t${n + 1}`, task: { ...TASK, ...task }, limit }));
    return core.startBatch(me, { run: null, tasks: all, most: 4, timeout: 20, ...more });
  };
  const wait = (run: string, summary: boolean | null = null, timeout = 20) => core.wait(me, { run, timeout, summary });
  /** The rows at this moment. */
  const look = (run: string) => wait(run, null, 0);
  const go = (): void => writeFileSync(join(folder, "go"), "");
  const activity = async (sid: unknown) => (await core.wait(me, { sid: String(sid), timeout: 20 })).body["activity"];
  /** Waits until somebody wants to end cli:stubborn, and returns its number. */
  const isAsked = async (): Promise<number> => {
    let pid = 0;
    await until("it is asked to end", () => {
      pid = existsSync(join(folder, "asked")) ? Number(readFileSync(join(folder, "asked"), "utf8")) : 0;
      return pid > 1;
    });
    return pid;
  };
  return { ...place, core, batch, wait, look, go, activity, isAsked };
}

describe("a batch", () => {
  test("has a row for each task in the order given, and trouble with one does not touch the others", async (t) => {
    const { batch } = await begun(t);
    const answer = await batch([
      { text: "one", id: "a", model: "m" }, { target: "cli:none" }, { target: "cli:fail" }, { folder: "relative" },
      { target: "a2a:far" }, { target: "claude" }, { text: "FAIL no tests" }, { text: "last" },
    ], { most: 3, run: "r" });
    const [first, none, fail, folder, far, island, soft, last] = rowsIn(answer);
    const { sid, duration_sec: spent, ...row } = first ?? {};
    assert.deepEqual([typeof sid, spent instanceof Float], ["string", true]);
    const right = { id: "a", target: "cli:echo", activity: "done", status: "ok", result: "one", process_exit_code: 0, ignored: ["model"] };
    assert.deepEqual(JSON.parse(JSON.stringify(row)), right);
    const lost = { sid: null, activity: "failed", status: "failed", duration_sec: null, process_exit_code: null };
    const error = "unknown cli target";
    assert.deepEqual(JSON.parse(JSON.stringify(none)), { id: "t2", target: "cli:none", ...lost, result: `FAIL ${error}`, error });
    assert.deepEqual([fail?.["status"], fail?.["result"], fail?.["process_exit_code"]], ["failed", "FAIL exit 3: no", 3]);
    assert.match(String(folder?.["error"]), /^folder must be an absolute path/);
    assert.deepEqual([far?.["error"], far?.["stderr"]], ["a2a start failed", "cannot connect: Connection refused"]);
    assert.match(`${island?.["error"]}\n${island?.["stderr"]}`, /^\[Errno 2\] No such file[^\n]+\n\[Errno 2\]/);
    assert.deepEqual([soft?.["status"], soft?.["result"], last?.["result"]], ["failed", "FAIL no tests", "last"]);
    const { sessions: _sessions, summary, ...others } = answer.body;
    assert.deepEqual(others, { run: "r", max_concurrent: 3, timed_out: false, counts: { ...NONE, total: 8, ok: 2, failed: 6 } });
    assert.ok(String(summary).startsWith("2/8 ok, 6 failed\n- [ok] a (cli:echo): one\n- [failed] t2 (cli:none): FAIL unknown cli target\n"));
  });

  test("answers at once if nobody wants to wait, and tells the rest later", async (t) => {
    const { batch, wait, look, go } = await begun(t);
    const { status, body } = await batch([{ target: "cli:waits", text: "one" }, { target: "cli:none" }], { timeout: null, most: 1 });
    const row = { sid: null, status: "queued" };
    const tasks = [{ id: "t1", target: "cli:waits", ...row }, { id: "t2", target: "cli:none", ...row }];
    assert.match(String(body["run"]), /^run-[0-9a-f]{12}$/);
    assert.deepEqual([status, body], [200, { run: body["run"], max_concurrent: 1, counts: { ...NONE, total: 2, queued: 2 }, tasks }]);
    const run = String(body["run"]);
    await until("the first one runs", async () => states(await look(run))[0] === "running");
    const running = await wait(run, null, 0.1);
    assert.deepEqual([running.body["timed_out"], states(running)], [true, ["running", "queued"]]);
    const [first, second] = rowsIn(running);
    assert.ok(/^cli-/.test(String(first?.["sid"])) && first?.["duration_sec"] instanceof Float);
    assert.deepEqual([second?.["activity"], second?.["sid"], second?.["result"]], ["queued", null, ""]);
    assert.equal(running.body["summary"], "0/2 ok, 1 running, 1 queued\n- [running] t1 (cli:waits): running\n- [queued] t2 (cli:none): queued");
    go();
    const over = await wait(run);
    assert.deepEqual([over.body["timed_out"], states(over)], [false, ["ok", "failed"]]);
    const { counts, summary, ...bare } = over.body;
    assert.deepEqual([(await wait(run)).body, (await wait(run, false)).body, counts !== undefined], [over.body, bare, summary !== undefined]);
  });

  test("runs so many of its tasks at the same time, and no more", async (t) => {
    const { batch, folder } = await begun(t);
    const texts = Array.from({ length: 12 }, (_, n) => `n-${n}`);
    const answer = await batch(texts.map((text) => ({ target: "cli:counts", text, limit: 30 })), { most: 3, run: "r" });
    assert.deepEqual(results(answer), texts);
    let [running, most] = [0, 0];
    for (const line of readFileSync(join(folder, "log"), "utf8").trimEnd().split("\n")) {
      running += line === "+" ? 1 : -1;
      most = Math.max(most, running);
    }
    assert.deepEqual([running, most], [0, 3]);
  });

  // What they do once they have a place takes each its own time, so registry.json does not have to have them in that order.
  test("starts its tasks in the order given, each as soon as the one before it has its place", async (t) => {
    const { store, clock, say } = await handStore(t);
    const tried: { readonly text: string; readonly joined: () => void; readonly end: () => void }[] = [];
    const start = ({ text }: { readonly text: string }, { joined }: Line): Promise<Answer> => {
      return new Promise((resolve) => void tried.push({ text, joined, end: () => resolve({ status: 400, body: { error: text } }) }));
    };
    const tasks = ["one", "two", "three", "four"].map((text) => ({ id: text, task: { ...TASK, text }, limit: null }));
    const batch = new Batch({ store, clock, say, cli: { start }, control: new ControlPlane() } as unknown as BatchParts, "r", 2, tasks);
    /** Those that have begun once everybody has done what he can. No time passes. */
    const names = async (): Promise<string> => {
      await clock.advance(0);
      await clock.advance(0);
      return tried.map(({ text }) => text).join(" ");
    };
    assert.equal(await names(), "one");
    tried[0]?.joined();
    assert.equal(await names(), "one two");
    tried[1]?.joined();
    assert.equal(await names(), "one two");
    tried[1]?.end(); // The one before it goes on.
    assert.equal(await names(), "one two three");
    tried[0]?.end();
    assert.equal(await names(), "one two three");
    tried[2]?.joined();
    assert.equal(await names(), "one two three four");
    tried.slice(2).forEach(({ end }) => end());
    await batch.over;
    assert.deepEqual(batch.rows().map(({ error }) => error), ["one", "two", "three", "four"]);
  });

  test("does not wait for ever for a task that does not even get into the line", async (t) => {
    const { store, clock, say } = await handStore(t);
    const asked: string[] = [];
    const start = ({ text }: { readonly text: string }): Promise<Answer> => {
      asked.push(text);
      // Such as a folder on a server that does not answer.
      return text === "hangs" ? new Promise(() => undefined) : Promise.resolve({ status: 400, body: { error: text } });
    };
    const parts = { store, clock, say, cli: { start }, control: new ControlPlane() } as unknown as BatchParts;
    const tasks = ["one", "hangs", "two", "three"].map((text) => ({ id: text, task: { ...TASK, text }, limit: null }));
    const batch = new Batch(parts, "r", 2, tasks);
    await clock.advance(999);
    assert.deepEqual(asked, ["one", "hangs"]);
    await clock.advance(1);
    assert.deepEqual([asked, batch.rows().map(({ status }) => status)], [["one", "hangs", "two", "three"], ["failed", "queued", "failed", "failed"]]);
  });

  test("goes on when whoever waits for it has left", async (t) => {
    const { core, wait, go } = await begun(t);
    const leave = new AbortController();
    const tasks = ["cli:waits", "cli:echo"].map((target, n) => ({ id: `t${n}`, task: { ...TASK, target }, limit: null }));
    const asked = core.startBatch({ ...me, gone: leave.signal }, { run: "r", tasks, most: 1, timeout: 20 });
    leave.abort(new Error("the client has gone"));
    await assert.rejects(asked, /the client has gone/);
    go();
    assert.deepEqual(states(await wait("r")), ["ok", "ok"]);
  });

  test("a disk that is full for one task has nothing to do with the others", async (t) => {
    let isFull = false;
    const disk = async (path: string, text: string): Promise<void> => {
      if (isFull) throw full();
      await replaceFile(path, text);
    };
    const { batch, go, look, wait, said } = await begun(t, { disk });
    await batch([{ target: "cli:waits" }, {}, {}], { most: 1, run: "r", timeout: null });
    await until("the first one runs", async () => states(await look("r"))[0] === "running");
    isFull = true;
    go();
    await until("the first two are over", async () => states(await look("r"))[1] !== "queued");
    isFull = false;
    const answer = await wait("r");
    assert.deepEqual(states(answer)[0], "ok");
    assert.match(String(rowsIn(answer)[1]?.["error"]), /^internal error: \[Errno 28\] /);
    assert.equal(rowsIn(answer)[1]?.["sid"], null);
    assert.deepEqual(said.filter((line) => !line.startsWith("cannot save registry.json")), []);
  });
});

describe("agents that stay after their turn", () => {
  const acp = (name: string, more: Task = {}): Task => ({ target: `acp:${name}`, ...more });

  test("give way to the next task, and each row stays as its turn has left it", async (t) => {
    const { batch, core, look } = await begun(t);
    const answer = await batch([...Array.from({ length: 6 }, () => acp("answers", { model: "m" })), acp("fails"), acp("broken"), acp("answers")], { run: "r" });
    const [ok, no, broken] = ["ok fine", "failed FAIL acp error 1: no credit", "failed FAIL acp start failed"];
    assert.deepEqual(rowsIn(answer).map(({ status, result }) => `${status} ${result}`), [...Array(6).fill(ok), no, broken, ok]);
    const [first, last] = [rowsIn(answer)[0], rowsIn(answer)[8]];
    assert.deepEqual([first?.["activity"], first?.["process_exit_code"], first?.["ignored"]], ["waiting_for_input", null, ["model"]]);
    assert.equal(rowsIn(answer)[7]?.["stderr"], "acp process exited (exit code 2)\nno login");
    // The first one has ended for the others, the last one is still there.
    assert.equal((await core.send(me, { sid: String(first?.["sid"]), text: "x" })).status, 410);
    const sid = String(last?.["sid"]);
    assert.equal((await core.send(me, { sid, text: "x" })).status, 200);
    await core.wait(me, { sid, timeout: 20 });
    assert.equal((await core.show(me, { sid, limit: 0, offset: 0, extract: "result" })).body["result"], "later");
    assert.deepEqual(await look("r"), answer);
  });

  test("wait for a place, are ended after their time, and are told of the end of paihuo", async (t) => {
    const { batch, core, go, look, wait } = await begun(t);
    const waits = Array.from({ length: 4 }, () => acp("waits"));
    await batch([...waits, acp("answers"), { target: "cli:echo", text: "quick" }], { most: 6, run: "r", timeout: null });
    // A command needs no place of theirs. It may be over before the last of the four agents is up.
    const four = ["running", "running", "running", "running"];
    await until("four run, and the command is over", async () => states(await look("r")).join() === [...four, "queued", "ok"].join());
    go();
    assert.deepEqual(results(await wait("r")), ["waited", "waited", "waited", "waited", "fine", "quick"]);
    const late = await batch([acp("hangs", { limit: 0.3 }), acp("answers", { limit: 20 })], { run: "late" });
    assert.deepEqual(results(late), ["FAIL task timeout after 0.3s", "fine"]);
    assert.equal(rowsIn(late)[0]?.["status"], "timed_out");
    const cut = batch([acp("hangs"), acp("answers"), acp("answers")], { run: "cut", most: 1 });
    await until("the first one runs", async () => states(await look("cut"))[0] === "running");
    await core.stopAgents();
    assert.deepEqual(results(await cut), Array(3).fill("FAIL paihuo stopped"));
  });
});

describe("the timeout of a task", () => {
  test("ends its turn, and tells of it only when the agent has ended", async (t) => {
    const { batch, wait, look, isAsked } = await begun(t);
    const isAlive = (pid: number): boolean => {
      try {
        return process.kill(pid, 0);
      } catch {
        return false;
      }
    };
    await batch([{ target: "cli:stubborn", limit: 0.5 }, { limit: 20, text: "quick" }], { run: "r", timeout: null });
    const pid = await isAsked();
    const early = await look("r");
    if (isAlive(pid)) assert.deepEqual([early.body["timed_out"], states(early)[0]], [true, "running"]);
    const answer = await wait("r");
    assert.ok(!isAlive(pid));
    const [row] = rowsIn(answer);
    const { sid: _sid, duration_sec: spent, ...others } = row ?? {};
    const error = "task timeout after 0.5s";
    const right = { id: "t1", target: "cli:stubborn", activity: "failed", status: "timed_out", result: `FAIL ${error}`, process_exit_code: -9, error };
    assert.deepEqual(JSON.parse(JSON.stringify(others)), right);
    assert.ok(spent instanceof Float && spent.value > 2);
    assert.deepEqual(answer.body["counts"], { ...NONE, total: 2, ok: 1, timed_out: 1 });
    assert.deepEqual(await wait("r"), answer);
  });

  test("is told in one step, however slow the disk is with the end of the turn", async (t) => {
    const disk = async (path: string, text: string): Promise<void> => {
      await new Promise((resolve) => setTimeout(resolve, 30));
      await replaceFile(path, text);
    };
    const { batch, look } = await begun(t, { disk });
    await batch([{ target: "cli:talks", text: "hang", limit: 0.2 }], { run: "r", timeout: null });
    const seen = new Set<string>();
    await until("it is over", async () => {
      const [row] = rowsIn(await look("r"));
      seen.add(`${row?.["activity"]} ${row?.["status"]} ${row?.["result"]}`);
      return row?.["status"] === "timed_out";
    });
    // Not for a moment what /stop makes of the session.
    assert.deepEqual([...seen], ["queued queued ", "processing running ", "failed timed_out FAIL task timeout after 0.2s"]);
  });

  test("leaves the conversation as /stop does, and what is said in it later is none of the batch", async (t) => {
    const { batch, core, wait, look, activity } = await begun(t);
    const answer = await batch([{ target: "cli:talks", text: "hang", limit: 0.3 }, { target: "cli:talks", text: "one", limit: 5 }], { run: "r" });
    assert.deepEqual([states(answer), results(answer)], [["timed_out", "ok"], ["FAIL task timeout after 0.3s", "one"]]);
    for (const { sid } of rowsIn(answer)) {
      assert.equal((await core.send(me, { sid: String(sid), text: "two" })).status, 200);
      assert.deepEqual(await look("r"), answer);
      assert.equal(await activity(sid), "done");
      assert.equal((await core.show(me, { sid: String(sid), limit: 0, offset: 0, extract: "result" })).body["result"], "two");
    }
    assert.deepEqual(await wait("r"), answer);
  });
});

describe("a task without a free place", () => {
  const four = Array.from({ length: 4 }, (): Task => ({ target: "cli:waits" }));

  test("stands in line, and a new single task does not come before it", async (t) => {
    const { batch, core, go, wait, look } = await begun(t);
    await batch([...four, { text: "five" }, { text: "six", limit: 30 }], { most: 6, run: "r", timeout: null });
    await until("four run", async () => states(await look("r")).filter((status) => status === "running").length === 4);
    const other = batch([{ text: "other" }], { run: "other" });
    assert.deepEqual(await core.start(me, TASK), { status: 429, body: { error: "cli concurrency limit" } });
    assert.deepEqual(states(await look("r")), ["running", "running", "running", "running", "queued", "queued"]);
    go();
    assert.deepEqual(results(await wait("r")), ["x", "x", "x", "x", "five", "six"]);
    assert.deepEqual(results(await other), ["other"]);
  });

  test("gives up after 60 seconds, or after its own timeout, which then begins anew with its turn", async (t) => {
    const clock = new HandClock(Date.now());
    const { batch, core, go, look } = await begun(t, { clock });
    await batch(four, { run: "first", timeout: null });
    await until("all places are taken", async () => (await core.start(me, TASK)).status === 429);
    await batch([{}, { limit: 30 }, { limit: 200 }, { target: "cli:none" }], { run: "r", timeout: null });
    await until("they stand in line", async () => states(await look("r"))[3] === "failed");
    await clock.advance(29_999);
    assert.deepEqual(states(await look("r")), ["queued", "queued", "queued", "failed"]);
    await clock.advance(1);
    assert.deepEqual(states(await look("r")), ["queued", "timed_out", "queued", "failed"]);
    await clock.advance(30_000);
    const answer = await look("r");
    assert.deepEqual(states(answer), ["failed", "timed_out", "queued", "failed"]);
    const error = "concurrency limit timeout: cli concurrency limit";
    for (const row of rowsIn(answer).slice(0, 2)) {
      assert.deepEqual([row["sid"], row["activity"], row["error"], row["result"], row["stderr"]], [null, "failed", error, `FAIL ${error}`, undefined]);
    }
    await clock.advance(139_000);
    go();
    await until("the third one is over", async () => {
      await clock.advance(20); // How long it looks for what a command has left behind counts by this clock too.
      return states(await look("r"))[2] === "ok";
    });
  });
});

describe("a label", () => {
  test("stands for one batch only, and not for one that was used before", async (t) => {
    const taken = { status: 409, body: { error: "run already exists" } };
    const { batch, core, activity } = await begun(t);
    const both = await Promise.all([batch([{}, {}], { run: "s" }), batch([{}], { run: "s" })]);
    assert.deepEqual([both[0]?.status, both[1]], [200, taken]);
    const { sid } = (await core.start(me, { ...TASK, run: "single" })).body;
    await activity(sid);
    assert.deepEqual(await batch([{}], { run: "single" }), taken);
    await batch([{ target: "cli:none" }], { run: "lost" }); // Also if nothing of it could start.
    assert.deepEqual(await batch([{}], { run: "lost" }), taken);
  });

  test("of a task that comes later does not make it part of the batch", async (t) => {
    const { batch, core, wait } = await begun(t);
    const answer = await batch([{ text: "one" }, { target: "cli:none" }], { run: "r" });
    assert.equal((await core.start(me, { ...TASK, run: "r" })).status, 200);
    assert.deepEqual(await wait("r"), answer);
  });

  test("stands for the sessions that were started after 64 more batches, as after a restart", async (t) => {
    const { batch, look, go } = await begun(t);
    const ids = async (run: string): Promise<unknown[]> => {
      const answer = await look(run);
      return answer.status === 200 ? rowsIn(answer).map(({ id }) => id) : [answer.status];
    };
    await batch([{ target: "cli:waits" }], { run: "runs", timeout: null });
    await batch([{ target: "cli:none" }], { run: "first" });
    await batch([{}, { target: "cli:none" }], { run: "echo" });
    for (let n = 3; n < 64; n += 1) await batch([{ target: "cli:none" }], { run: `n-${n}` });
    assert.deepEqual([await ids("runs"), await ids("first"), await ids("echo")], [["t1"], ["t1"], ["t1", "t2"]]);
    for (const run of ["n-64", "n-65"]) await batch([{ target: "cli:none" }], { run });
    assert.deepEqual([await ids("runs"), await ids("first"), await ids("echo"), await ids("n-3")], [["t1"], [404], [undefined], ["t1"]]);
    assert.equal((await batch([{}], { run: "echo" })).status, 409);
    assert.equal((await batch([{}], { run: "first" })).status, 200);
    go();
  });
});

test("16 batches may be under way, and one that is over makes room", async (t) => {
  const { batch, wait, go } = await begun(t);
  const waits = [{ target: "cli:waits" }];
  const begin = (n: number) => batch(waits, { run: `r-${n}`, timeout: null });
  const answers = await Promise.all(Array.from({ length: 17 }, (_, n) => begin(n)));
  assert.deepEqual(answers.map(({ status }) => status), [...Array<number>(16).fill(200), 429]);
  assert.deepEqual(answers[16]?.body, { error: "fanout concurrency limit" });
  assert.equal((await batch(waits, { run: "r-0" })).status, 429); // Before its label is looked at.
  go();
  assert.deepEqual(states(await wait("r-0")), ["ok"]);
  assert.equal((await begin(17)).status, 200);
  for (let n = 1; n < 18; n += 1) if (n !== 16) assert.deepEqual(states(await wait(`r-${n}`)), ["ok"]); // In turn, four at a time.
});

test("when paihuo ends, whoever waits for a batch is told what has become of each task", async (t) => {
  const { batch, core, look } = await begun(t);
  const waits = Array.from({ length: 3 }, (): Task => ({ target: "cli:waits" }));
  const tasks = [...waits, { target: "cli:waits", limit: 60 }, { target: "cli:none" }]; // The last one is not even looked at.
  const running = batch(tasks, { run: "running" });
  await until("they run", async () => states(await look("running")).filter((status) => status === "running").length === 4);
  const inLine = batch([{}, { limit: 60 }], { run: "line", most: 1 });
  await until("the other batch has begun", async () => (await look("line")).status === 200);
  await core.stopAgents();
  assert.deepEqual(await batch([{}]), { status: 503, body: { error: "paihuo is stopping" } });
  core.giveUp();
  const stopped = "FAIL paihuo stopped";
  const [first, second] = [await running, await inLine];
  assert.deepEqual([first.body["timed_out"], second.body["timed_out"]], [false, false]);
  assert.deepEqual([results(first), results(second)], [Array(5).fill(stopped), [stopped, stopped]]);
  const errors = rowsIn(first).map(({ sid, error }) => [sid === null, error]);
  assert.deepEqual(errors, [...Array(4).fill([false, undefined]), [true, "paihuo stopped"]]);
});

test("a task that is just being ended for its timeout has that as its end, also if paihuo ends", async (t) => {
  const { batch, core, isAsked } = await begun(t);
  const waiting = batch([{ target: "cli:stubborn", limit: 0.3 }], { run: "r" });
  await isAsked();
  await core.stopAgents();
  core.giveUp();
  assert.deepEqual(results(await waiting), ["FAIL task timeout after 0.3s"]);
});

test("whoever waits when paihuo ends before the agents do is told so", async (t) => {
  const { batch, core, look, go } = await begun(t);
  const waiting = batch([{ target: "cli:waits" }, {}], { run: "w", most: 1 });
  await until("it runs", async () => states(await look("w"))[0] === "running");
  core.giveUp();
  assert.deepEqual(await waiting, { status: 503, body: { error: "paihuo is stopping" } });
  go();
});
