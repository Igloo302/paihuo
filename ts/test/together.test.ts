/** Sessions of this machine, of a node and of Vibe Island in one question. What each of them does alone is in wait.test.ts, node-*.test.ts and island-*.test.ts. */

import assert from "node:assert/strict";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import type { Answer, Caller, WaitQuestion } from "../src/core/core.ts";
import type { Said } from "../src/core/island-program.ts";
import { Raw } from "./a2a-help.ts";
import { until } from "./help.ts";
import { FAILS, LATE, SID, me, says, withIsland } from "./island-help.ts";
import type { Script } from "./island-help.ts";
import { Box, said, writeNodes } from "./node-help.ts";

type Row = Readonly<Record<string, unknown>>;
const FAR = "box/cli-1";
const OURS = "cli-1";
const NAMES = [FAR, SID, OURS];
const PAST = {
  runs: { r: NAMES.map((sid) => ({ sid })) },
  sessions: { [FAR]: { target: "box/cli:stub", run: "r", node: "box" }, [SID]: { target: "claude", run: "r" }, [OURS]: { kind: "cli", target: "cli:x", expired: true, settled: true, activity: "done", result: "ours", at: "2026-12-24T01:02:03Z" } },
};
const LOST = (why: string): string => `the turn is over, but its conclusion could not be fetched: wait again, or use show with extract=result (${why})`;
const never = (): Promise<never> => new Promise(() => undefined);
const listed = (activity: string, more: object = {}): Said => says({ sessions: [{ sid: SID, activity, ...more }] });
const shown = (text: string): Said => says({ items: [{ text }] });
const task = (target: string) => ({ target, text: "x", report: false, folder: null, model: null, effort: null });
const run = (timeout: number, name = "r", summary: boolean | null = null): WaitQuestion => ({ run: name, timeout, summary });
const sids = (timeout: number): WaitQuestion => ({ sids: NAMES, timeout, summary: true });

function rowsIn({ status, body }: Answer): Row[] {
  assert.equal(status, 200, JSON.stringify(body));
  const all = typeof body["stdout"] === "string" ? (JSON.parse(body["stdout"]) as Record<string, unknown>) : body;
  return JSON.parse(JSON.stringify(all["sessions"] ?? all["targets"])) as Row[];
}
/** The fields of all rows, one list for each field. */
const columns = (answer: Answer, ...names: string[]): unknown[][] => names.map((name) => rowsIn(answer).map((row) => row[name]));

/** Whether a file is read, or a question is on its way to a node or waits there. */
const isBusy = (): boolean => process.getActiveResourcesInfo().some((name) => /^(?:FSReq|TCPSocket|TCPConnect|GetAddr)/.test(name));

async function begun(t: TestContext, script: Script) {
  const place = await withIsland(t, script, {}, PAST);
  const box = await Box.listening(t);
  box.change("cli-1");
  writeNodes(place.folder, { box });
  /** What somebody who waits has been told, and after how many seconds. */
  const wait = (question: WaitQuestion, caller = me) => {
    const [found, began] = [{ promise: place.core.wait(caller, question), answer: null as Answer | null, seconds: 0 }, place.clock.now()];
    found.promise.then((answer) => Object.assign(found, { answer, seconds: (place.clock.now() - began) / 1000 }), () => undefined);
    return found;
  };
  /** The clock of the test is quicker than a slow computer. So it goes on only when the answers of the node are there, or keep us waiting. */
  const pass = async (seconds: number): Promise<void> => {
    for (let left = seconds; left > 0; left -= 0.5) {
      const end = performance.now() + 100;
      while (isBusy() && performance.now() < end) await new Promise((resolve) => setTimeout(resolve, 5));
      await place.pass(0.5);
    }
  };
  /** The batch as it is now. */
  const look = async (): Promise<Answer> => {
    const { promise } = wait(run(0, "b"));
    await pass(0.5); // It may ask for a conclusion first.
    return promise;
  };
  const asks = (what: string): number => place.command.asked.filter(([[first]]) => first === what).length;
  return { ...place, box, wait, look, asks, pass };
}

describe("a wait for all of them", () => {
  test("asks Vibe Island first, and then the node for a second at least", async (t) => {
    for (const question of [run(2), run(2, "r", true), sids(2)]) {
      const { wait, box, clock, asks, pass } = await begun(t, (words) => (words[0] === "show" ? shown("RESULT: island") : new Promise((resolve) => void clock.after(5000, () => resolve(listed("processing"))))));
      const asked = wait(question);
      await until("Vibe Island is asked", () => asks("sessions") === 1);
      await pass(4.5);
      assert.deepEqual(box.heard, []);
      await pass(0.5);
      const answer = await asked.promise;
      assert.deepEqual(columns(answer, "sid", "activity"), [NAMES, ["done", "processing", "done"]]);
      assert.deepEqual([answer.body["timed_out"], asks("sessions"), box.asked("/wait")], [true, 1, [{ sid: "cli-1", timeout: "1" }]]);
    }
  });

  test("for a run asks no node if Vibe Island does not say what it does, and stops asking if that happens later", async (t) => {
    const { wait, box, command, pass } = await begun(t, () => FAILS);
    assert.deepEqual(await wait(run(9)).promise, { status: 502, body: { error: "sessions failed", stderr: "no app" } });
    assert.deepEqual(box.heard, []);
    command.script = () => listed("processing");
    box.change("cli-1", { activity: "processing" });
    const asked = wait(run(100));
    await until("the node is asked", () => box.open === 1);
    command.script = () => LATE;
    await pass(3);
    assert.deepEqual([asked.answer?.status, asked.seconds], [504, 3]);
    await until("nobody asks the node any more", () => box.open === 0);
  });

  test("for several goes on when each of them fails in the middle, and tells of the trouble in its row", async (t) => {
    const { wait, box, command, pass } = await begun(t, () => listed("processing", { attention: "permission" }));
    box.change("cli-1", { activity: "processing" });
    const [short, long] = [wait(sids(5)), wait(run(100, "r", true))];
    await until("both ask the node", () => box.open === 2);
    command.script = ([what]) => (what === "show" ? shown("RESULT: island") : FAILS);
    box.close();
    await pass(3);
    await until("the node is away", async () => (await pass(1), short.answer !== null));
    assert.deepEqual(columns(short.answer ?? assert.fail(), "sid", "activity", "status", "error", "attention"), [NAMES, [null, null, "done"], ["failed", "failed", "ok"], ["node unreachable", "sessions failed", undefined], [undefined, undefined, undefined]]);
    await box.listen();
    box.change("cli-1", { activity: "waiting_for_input", result: "node" });
    command.script = ([what]) => (what === "show" ? shown("RESULT: FAIL island") : listed("done"));
    await until("both are over", async () => (await pass(1), long.answer !== null));
    const answer = await long.promise;
    assert.deepEqual(columns(answer, "sid", "activity", "status", "result", "error"), [NAMES, ["waiting_for_input", "done", "done"], ["ok", "failed", "ok"], ["node", "FAIL island", "ours"], Array(3).fill(undefined)]);
    assert.deepEqual([answer.body["timed_out"], answer.body["run"], answer.body["summary"]], [false, "r", `2/3 ok, 1 failed\n- [ok] box/cli:stub (${FAR}): node\n- [failed] claude (${SID}): FAIL island\n- [ok] cli:x (${OURS}): ours`]);
  });

  test("does not ask Vibe Island again while the last answer of the node is on its way", async (t) => {
    for (const question of [run(4), sids(4)]) {
      const { wait, box, asks, pass, clock } = await begun(t, () => listed("processing"));
      const over = clock.now() + 4000;
      const go = Promise.withResolvers<null>();
      box.change("cli-1", { activity: "processing" });
      box.script("/wait", { activity: "processing", timed_out: true }, () => go.promise);
      const asked = wait(question);
      await until("the node is asked", () => box.heard.length === 1 && asks("sessions") === 1);
      await until("and once more", async () => (await pass(0.5), box.heard.length === 2));
      await until("the time is up", async () => (await pass(0.5), clock.now() > over));
      const before = asks("sessions");
      await until("it would be time for a look", async () => (await pass(0.5), clock.now() >= over + 2500));
      box.change("cli-1", { activity: "done", duration_sec: 7 });
      go.resolve(null);
      assert.deepEqual(columns(await asked.promise, "activity", "duration_sec"), [["done", "processing", "done"], [7, null, null]]);
      assert.equal(asks("sessions"), before);
    }
  });

  test("looks for all conclusions at the same time, and not for longer than for one of them", async (t) => {
    const stderr = "s".repeat(9000);
    const { wait, box, pass, asks } = await begun(t, ([what]) => (what === "show" ? says("", { exit: 1, stderr }) : listed("done")));
    box.script("/show", said(500, { error: "x", stderr }));
    const asked = wait(sids(1));
    await until("they do not come", async () => (await pass(1), asked.answer !== null));
    const cut = stderr.slice(0, 6000);
    assert.deepEqual(columns(await asked.promise, "status", "result", "error", "stderr"), [["failed", "failed", "ok"], ["", "", "ours"], [LOST("x"), LOST("show failed"), undefined], [cut, cut, undefined]]);
    // One after the other would take 18.
    assert.deepEqual([asked.seconds < 15, asks("show") > 1, box.asked("/show").length > 1], [true, true, true], String(asked.seconds));
  });

  test("ends when its client leaves and when paihuo ends, whoever has not answered", async (t) => {
    for (const step of ["sessions", "/wait", "show", "/show"]) {
      const { wait, box, core, asks } = await begun(t, ([what]) => (what === step ? never() : what === "show" ? shown("fine") : listed("done")));
      if (step.startsWith("/")) box.script(step, never);
      const leave = new AbortController();
      const gone = wait(sids(100), { ...me, gone: leave.signal }).promise;
      const stays = wait(sids(100));
      await until("both have asked", () => asks(step) + box.asked(step).length >= (step === "sessions" ? 1 : 2));
      leave.abort(new Error("the client has gone"));
      await assert.rejects(gone, /the client has gone/, step);
      core.giveUp();
      const { status, body } = await stays.promise;
      if (step === "sessions" || step === "/wait") assert.deepEqual([status, body["error"]], [503, "paihuo is stopping"], step);
      else assert.deepEqual(columns({ status, body }, "activity", "status")[0], ["done", "done", "done"], step);
      await until("the node is not asked any more", () => box.open === 0);
    }
  });

  test("is refused as a whole if another paihuo asks, before anybody is asked", async (t) => {
    const { core, box, command } = await begun(t, () => listed("done"));
    const refused = { status: 400, body: { error: "no second hop" } };
    for (const question of [run(5), run(5, "r", true), sids(5)]) assert.deepEqual(await core.wait({ ...me, hop: true }, question), refused);
    assert.deepEqual([box.heard, command.asked], [[], []]);
  });
});

describe("the lists", () => {
  const targets = says({ v: 1, targets: [{ id: "claude" }] });
  const answers: Script = ([, word]) => (word === "--list" ? targets : listed("processing", { attention: "permission", createdAt: "2026-12-25T01:02:03Z" }));

  test("have the rows of Vibe Island and ours by their age, and after them those of the node", async (t) => {
    const { core, box } = await begun(t, answers);
    box.change("cli-1", { attention: "question", createdAt: "2027-01-01T00:00:00Z" });
    const [all, pending, both] = [await core.sessions(me), await core.pending(me), await core.targets(me)];
    assert.deepEqual(columns(all, "sid", "mine", "node"), [[SID, OURS, FAR], [true, true, true], [undefined, undefined, "box"]]);
    assert.deepEqual(columns(pending, "sid"), [[SID, FAR]]);
    assert.deepEqual(columns(both, "id"), [["claude", "box/cli:stub"]]);
    for (const { body } of [all, pending, both]) assert.deepEqual([Object.keys(body), body["nodes"]], [["exit_code", "stderr", "stdout", "nodes"], new Map([["box", "ok"]])]);
    assert.equal((JSON.parse(String(both.body["stdout"])) as { v?: number }).v, 1);
  });

  test("say what is wrong with each of them, and have the rows of the others", async (t) => {
    const { core, box, command } = await begun(t, answers);
    box.script("/sessions", said(500, { error: "x" }));
    command.script = () => FAILS;
    command.programs = "/sbin/launchd\n";
    const { status, body } = await core.sessions(me);
    assert.deepEqual([status, columns({ status, body }, "sid"), body["island"], body["exit_code"], body["nodes"]], [200, [[OURS]], "not_running", 1, new Map([["box", "x (HTTP 500)"]])]);
    command.hasGone = true;
    box.script("/sessions", null);
    const gone = await core.sessions(me);
    assert.deepEqual([columns(gone, "sid"), gone.body["island"], gone.body["nodes"]], [[[OURS, FAR]], "missing", new Map([["box", "ok"]])]);
  });

  test("fail as a whole only if Vibe Island is open and too slow", async (t) => {
    const { core } = await begun(t, () => LATE);
    const { status, body } = await core.sessions(me);
    assert.deepEqual([status, body["error"], "nodes" in body], [504, "timeout", false]);
  });

  test("a client that leaves while both are still busy harms nobody", async (t) => {
    const { core, box, command } = await begun(t, never);
    box.script("/targets", never).script("/sessions", never).script("/pending", never);
    const leave = new AbortController();
    const caller: Caller = { ...me, gone: leave.signal };
    const lists = [core.targets(caller), core.sessions(caller), core.pending(caller)].map((list) => assert.rejects(list, /the client has gone/));
    await until("all are asked", () => box.open === 3 && command.asked.length === 3);
    leave.abort(new Error("the client has gone"));
    await Promise.all(lists);
    await until("the node is not asked any more", () => box.open === 0);
  });
});

describe("a batch with all of them", () => {
  const tasks = ["box/cli:stub", "claude"].map((target, n) => ({ id: `t${n + 1}`, limit: null, task: task(target) }));

  test("each task has its own row, and each keeps what it needed from the user when it fails", async (t) => {
    const { core, box, look } = await begun(t, ([what]) => (what === "start" ? says({ sid: SID }) : listed("processing", { attention: "permission" })));
    box.script("/start", { sid: "cli-1" }).change("cli-1", { activity: "processing", attention: "question" });
    const limited = tasks.map((one) => ({ ...one, limit: 4 }));
    await core.startBatch(me, { run: "b", tasks: limited, most: 4, timeout: null });
    const needs = async (): Promise<unknown[][]> => columns(await look(), "status", "attention");
    box.script("/wait", { activity: "processing", timed_out: true, attention: "question" }, null);
    await until("both have asked for something", async () => JSON.stringify(await needs()) === '[["running","running"],["question","permission"]]');
    await until("both are over", async () => String((await needs())[0]) === "timed_out,timed_out");
    assert.deepEqual(await needs(), [["timed_out", "timed_out"], ["question", "permission"]]);
    assert.deepEqual(box.asked("/stop"), [{ sid: "cli-1" }]);
  });

  test("a task that could not be stopped when its time was up goes on, and paihuo says so", async (t) => {
    const { core, box, look, said: lines } = await begun(t, ([what]) => (what === "start" ? says({ sid: SID }) : what === "stop" ? FAILS : listed("processing")));
    box.script("/start", { sid: "cli-1" }).script("/stop", new Raw()).change("cli-1", { activity: "processing" });
    box.script("/wait", { activity: "processing", timed_out: true });
    await core.startBatch(me, { run: "b", tasks: tasks.map((one) => ({ ...one, limit: 1 })), most: 4, timeout: null });
    await until("both are over", async () => String(columns(await look(), "status")[0]) === "timed_out,timed_out");
    assert.deepEqual([...lines].sort(), [`batch stop ${SID} failed: no app`, `batch stop ${FAR} failed: no answer from node`]);
  });

  test("a message into one of the sessions leaves only that task without its conclusion", async (t) => {
    // What has come of the message to Vibe Island, and whether somebody may have begun a turn with it.
    const outcomes = { "it is sent": [says("fine"), true], "nobody knows": [LATE, true], "it says no": [says("", { exit: 3, stderr: "busy" }), true], "its command cannot be started": [says("", { exit: 127 }), false] } as const;
    for (const [name, [sent, isLater]] of Object.entries(outcomes)) {
      let show = FAILS;
      const { core, box, wait, look } = await begun(t, ([what]) => (what === "start" ? says({ sid: SID }) : what === "send" ? sent : what === "show" ? show : listed("done")));
      box.script("/start", { sid: "cli-1" }).script("/show", new Raw());
      await core.startBatch(me, { run: "b", tasks, most: 4, timeout: null });
      await until("both are over", async () => rowsIn(await look()).every(({ activity }) => activity === "done"));
      await core.send(me, { sid: SID.slice(0, 8), text: "more" });
      show = shown("RESULT: of the later turn");
      box.script("/show", null);
      const answer = await wait(run(60, "b")).promise;
      assert.deepEqual(columns(answer, "status", "result", "error"), [["ok", isLater ? "failed" : "ok"], ["fine", isLater ? "" : "of the later turn"], [undefined, isLater ? LOST("show failed") : undefined]], name);
    }
  });

  test("a message that goes out while its app is closed changes nothing", async (t) => {
    let isOpen = false;
    const { core, look, wait, command } = await begun(t, ([what]) => (what === "start" ? says({ sid: SID }) : what === "sessions" ? listed("done") : isOpen ? shown("RESULT: at last") : FAILS));
    await core.startBatch(me, { run: "b", tasks: tasks.slice(1), most: 4, timeout: null });
    await until("it is over", async () => rowsIn(await look())[0]?.["activity"] === "done");
    command.programs = "/sbin/launchd\n";
    assert.equal((await core.send(me, { sid: SID, text: "more" })).body["island"], "not_running");
    isOpen = true;
    assert.deepEqual(columns(await wait(run(60, "b")).promise, "status", "result", "error"), [["ok"], ["at last"], [undefined]]);
  });

  test("the end of paihuo waits for none of them", async (t) => {
    const { core, box, pass, wait, command } = await begun(t, ([what]) => (what === "start" ? says({ sid: SID }) : listed("processing")));
    box.script("/start", { sid: "cli-1" }).change("cli-1", { activity: "processing" });
    await core.startBatch(me, { run: "b", tasks, most: 4, timeout: null });
    const asked = wait(run(60, "b"));
    await until("both run", async () => (await pass(0.5), box.open === 1 && command.asked.length > 1));
    await core.stopAgents();
    assert.deepEqual(columns(await asked.promise, "status", "result"), [["failed", "failed"], ["FAIL paihuo stopped", "FAIL paihuo stopped"]]);
    assert.deepEqual([box.asked("/stop"), command.asked.filter(([[what]]) => what === "stop")], [[], []]);
  });
});
