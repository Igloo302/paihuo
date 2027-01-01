import assert from "node:assert/strict";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import type { Answer, Caller } from "../src/core/answer.ts";
import { Island } from "../src/core/island.ts";
import { NodeSessions } from "../src/core/node-sessions.ts";
import { Nodes } from "../src/core/nodes.ts";
import type { Store } from "../src/core/store.ts";
import { Targets } from "../src/core/targets.ts";
import { wait } from "../src/core/wait.ts";
import type { WaitQuestion } from "../src/core/wait.ts";
import { endForAll } from "../src/os/clock.ts";
import type { Clock } from "../src/os/clock.ts";
import { Float, writeJson } from "../src/os/json.ts";
import { Queue } from "../src/os/queue.ts";
import { until } from "./help.ts";
import { HandCommand } from "./island-help.ts";
import { full, handStore, turn } from "./store-help.ts";

// What it answers about sessions that do not run is in the vectors, see core.test.ts.

const RUNS = { kind: "cli", target: "cli:x", activity: "processing", result: "", duration_sec: null, process_exit_code: null };
const OVER = { activity: "done", result: "fine", settled: true, duration_sec: new Float(2.5), process_exit_code: 0 };
const one = (sid: string, timeout = 100): WaitQuestion => ({ sid, timeout });
const several = (sids: readonly string[], timeout = 100): WaitQuestion => ({ sids, timeout, summary: true });

/** Counts what is waited for. */
class Counter {
  timers = 0;
  listeners = 0;
  /** Timers since the start, and looks at a session. */
  begun = 0;
  looks = 0;

  watch(store: Store, clock: Clock): Clock {
    const [on, get] = [store.on.bind(store), store.get.bind(store)];
    store.get = (sid) => {
      this.looks += 1;
      return get(sid);
    };
    store.on = (listener) => {
      this.listeners += 1;
      const off = on(listener);
      return () => {
        this.listeners -= 1;
        off();
      };
    };
    const after: Clock["after"] = (ms, call) => {
      this.timers += 1;
      this.begun += 1;
      const callOff = clock.after(ms, call);
      return () => {
        this.timers -= 1;
        callOff();
      };
    };
    return { now: () => clock.now(), date: () => clock.date(), after };
  }
}

/** A Store in which turns can run, and what somebody who waits is told. */
async function waiting(t: TestContext, registry: object = { runs: {}, sessions: {} }) {
  const place = await handStore(t, registry);
  const { store, disk } = place;
  const count = new Counter();
  const ending = endForAll();
  const { folder, say } = place;
  const [clock, command, nodes] = [count.watch(store, place.clock), new HandCommand(), new Nodes(new Targets(folder, folder, say), say)];
  const far = new NodeSessions({ store, nodes, clock, folder, home: folder, say, queue: new Queue(), environment: {}, ownKey: null, ending: ending.signal });
  const parts = { store, clock, far, island: new Island(command, clock), ending: ending.signal };
  const leave = new AbortController();
  const me: Caller = { hop: false, may: "all", gone: leave.signal };
  const ask = (question: WaitQuestion, caller = me) => {
    const asked = { answer: null as Answer | null, promise: wait(parts, caller, question) };
    asked.promise.then((answer) => (asked.answer = answer), () => undefined);
    return asked;
  };
  const begin = async (...sids: readonly string[]): Promise<void> => {
    for (const sid of sids) store.change(sid, "begin", { ...RUNS, run: "r" });
    await disk.end();
  };
  return { ...place, command, count, ending, leave, ask, begin };
}

function bodyOf(answer: Answer | null): Record<string, unknown> {
  assert.ok(answer !== null, "there is no answer yet");
  return JSON.parse(writeJson(answer.body)) as Record<string, unknown>;
}

describe("the end of a turn", () => {
  test("is told at once, but not before it is on the disk", async (t) => {
    const { store, disk, clock, ask, begin, count } = await waiting(t);
    await begin("cli-1");
    const [alone, together, run] = [ask(one("cli-1")), ask(several(["cli-1"])), ask({ run: "r", timeout: 100, summary: null })];
    await clock.advance(2500);
    store.change("cli-1", "end", OVER);
    await turn();
    // After a crash now, the turn would be one that was cut off.
    assert.deepEqual([alone.answer, together.answer, run.answer], [null, null, null]);
    const late = ask(one("cli-1"));
    await turn();
    assert.equal(late.answer, null); // Who comes in between would be told too early as well.
    await disk.end();
    const row = { sid: "cli-1", activity: "done", duration_sec: 2.5, process_exit_code: 0 };
    for (const { answer } of [alone, late]) assert.deepEqual(bodyOf(answer), { ...row, timed_out: false });
    assert.deepEqual(bodyOf(run.answer), { run: "r", sessions: [row], timed_out: false });
    assert.deepEqual((bodyOf(together.answer)["sessions"] as object[])[0], { ...row, target: "cli:x", result: "fine", status: "ok" });
    assert.deepEqual([count.listeners, count.timers], [0, 0]);
  });

  test("is told also if the disk does not take it", async (t) => {
    const { store, disk, ask, begin } = await waiting(t);
    await begin("cli-1");
    const { promise } = ask(one("cli-1"));
    store.change("cli-1", "end", OVER);
    await disk.end(full());
    const { status, body } = await promise;
    assert.deepEqual([status, body["activity"], body["timed_out"]], [200, "done", false]);
  });

  test("that is followed by the next turn does not count", async (t) => {
    const { store, disk, ask, begin } = await waiting(t);
    await begin("cli-1");
    const asked = ask(one("cli-1"));
    store.change("cli-1", "end", OVER);
    await turn();
    store.change("cli-1", "begin", RUNS);
    await disk.end();
    await disk.end();
    assert.equal(asked.answer, null); // What `show` has now is that of the second one.
    store.change("cli-1", "end", { ...OVER, activity: "failed", process_exit_code: 3 });
    await disk.end();
    const body = bodyOf(asked.answer);
    assert.deepEqual([body["activity"], body["process_exit_code"], body["timed_out"]], ["failed", 3, false]);
  });

  test("a question of the agent is an end, too", async (t) => {
    const { store, disk, ask, begin } = await waiting(t);
    await begin("cli-1");
    const asked = ask(one("cli-1"));
    store.change("cli-1", "waiting", { attention: "permission" }); // This one is for the user: the turn goes on.
    await disk.end();
    assert.equal(asked.answer, null);
    store.change("cli-1", "end", { ...OVER, activity: "waiting_for_input", attention: "input-required" });
    await disk.end();
    const body = bodyOf(asked.answer);
    assert.deepEqual([body["activity"], body["attention"]], ["waiting_for_input", "input-required"]);
  });

  test("of all of them ends a wait for several, and only that", async (t) => {
    const { store, disk, ask, begin } = await waiting(t);
    await begin("cli-1", "cli-2");
    const [run, sids] = [ask({ run: "r", timeout: 100, summary: true }), ask(several(["cli-2", "cli-1"]))];
    store.change("cli-2", "end", OVER);
    await disk.end();
    assert.deepEqual([run.answer, sids.answer], [null, null]);
    store.change("cli-1", "end", { ...OVER, result: "FAIL no" });
    await disk.end();
    const first = bodyOf(run.answer);
    assert.deepEqual(first["counts"], { total: 2, ok: 1, failed: 1, timed_out: 0, running: 0, queued: 0 });
    assert.deepEqual(Object.keys(first), ["sessions", "timed_out", "counts", "summary", "run"]);
    assert.equal(bodyOf(sids.answer)["summary"], "1/2 ok, 1 failed\n- [ok] cli:x (cli-2): fine\n- [failed] cli:x (cli-1): FAIL no");
  });
});

describe("the end of the time", () => {
  test("shows how long the turn has taken so far", async (t) => {
    const { clock, ask, begin } = await waiting(t);
    await clock.advance(5000);
    await begin("cli-1");
    await clock.advance(1000);
    const [alone, run, sids] = [ask(one("cli-1", 2)), ask({ run: "r", timeout: 2, summary: null }), ask(several(["cli-1"], 2))];
    await clock.advance(1900);
    assert.equal(alone.answer, null);
    await clock.advance(150);
    const row = { sid: "cli-1", activity: "processing", duration_sec: 3, process_exit_code: null };
    assert.deepEqual(bodyOf(alone.answer), { ...row, timed_out: true });
    assert.deepEqual(bodyOf(run.answer), { run: "r", sessions: [row], timed_out: true });
    const [first] = bodyOf(sids.answer)["sessions"] as object[];
    assert.deepEqual(first, { ...row, target: "cli:x", result: "", status: "running" });
  });

  test("comes for a session on a node that is gone, whatever else happens", async (t) => {
    const far = { target: "box/cli:x", node: "box", run: "r" };
    const runs = { r: [{ sid: "box/cli-1" }, { sid: "cli-1" }] };
    const { store, clock, disk, count, ask, leave } = await waiting(t, { runs, sessions: { "box/cli-1": far, "cli-1": { ...RUNS, ...OVER, duration_sec: 1 } } });
    const asked = ask({ run: "r", timeout: 5, summary: null });
    await until("the wait has begun", () => count.timers === 1);
    await clock.advance(4000);
    store.change("cli-1", "archive", { archived: true });
    await disk.end();
    assert.equal(asked.answer, null);
    await clock.advance(1000);
    const body = bodyOf(asked.answer);
    assert.equal(body["timed_out"], true);
    assert.equal((body["sessions"] as { error?: string }[])[0]?.error, "node is gone");
    const hop = { hop: true, may: "all", gone: leave.signal } as const;
    const refused = { status: 400, body: { error: "no second hop" } };
    assert.deepEqual(await ask({ run: "r", timeout: 5, summary: false }, hop).promise, refused);
  });
});

describe("a session that is gone meanwhile", () => {
  test("is not waited for any longer", async (t) => {
    const { store, disk, ask, begin } = await waiting(t);
    await begin("cli-1");
    const [alone, run, sids] = [ask(one("cli-1")), ask({ run: "r", timeout: 100, summary: null }), ask(several(["cli-1"]))];
    store.remove(new Set(["cli-1"]));
    await disk.end();
    assert.deepEqual(await alone.promise, { status: 404, body: { error: "sid not found" } });
    const none = { sid: "cli-1", activity: "missing", duration_sec: null, process_exit_code: null };
    assert.deepEqual(bodyOf(run.answer), { run: "r", sessions: [none], timed_out: false });
    const row = { ...none, target: "cli:x", error: "sid not found", result: "FAIL sid not found", status: "failed" };
    assert.deepEqual(bodyOf(sids.answer)["sessions"], [row]);
  });
});

test("a session is known by its first characters, also when it is gone", async (t) => {
  const { store, disk, ask, begin } = await waiting(t);
  await begin("cli-123456");
  const [alone, sids] = [ask(one("cli-12")), ask(several(["cli-12"]))];
  const rowIn = (answer: Answer | null): unknown[] => {
    const [row = {}] = bodyOf(answer)["sessions"] as Record<string, unknown>[];
    return [row["sid"], row["target"], row["activity"]];
  };
  store.change("cli-123456", "end", OVER);
  await disk.end();
  assert.equal(bodyOf(alone.answer)["sid"], "cli-123456");
  assert.deepEqual(rowIn(sids.answer), ["cli-123456", "cli:x", "done"]);
  store.change("cli-123456", "begin", RUNS);
  await disk.end();
  const again = ask(several(["cli-12"]));
  store.remove(new Set(["cli-123456"]));
  await disk.end();
  assert.deepEqual(rowIn(again.answer), ["cli-12", "cli:x", "missing"]);
});

test("a session is found once, and one that begins later does not make its name ambiguous", async (t) => {
  const { store, disk, ask, begin } = await waiting(t);
  await begin("cli-123456");
  const asked = ask(several(["cli-1234"]));
  store.change("cli-123499", "begin", RUNS); // While nodes.json is read.
  await turn();
  store.change("cli-123456", "end", OVER);
  await disk.end();
  await disk.end();
  const [row] = bodyOf(asked.answer)["sessions"] as Record<string, unknown>[];
  assert.deepEqual([row?.["sid"], row?.["status"], row?.["result"]], ["cli-123456", "ok", "fine"]);
});

describe("nobody waits any more", () => {
  test("when the client has left", async (t) => {
    const { store, ask, begin, leave, count } = await waiting(t);
    await begin("cli-1");
    const asked = [ask(one("cli-1")), ask({ run: "r", timeout: 100, summary: null }), ask(several(["cli-1"]))];
    await turn();
    assert.deepEqual([count.listeners, count.timers], [3, 3]);
    const reason = new Error("the client has gone");
    leave.abort(reason);
    for (const { promise } of asked) await assert.rejects(promise, reason);
    assert.deepEqual([count.listeners, count.timers], [0, 0]);
    await assert.rejects(ask(one("cli-1")).promise, reason); // It had left before.
    assert.equal(store.isRunning("cli-1"), true);
  });

  test("when the client has left while the end of a turn was written", async (t) => {
    const { store, disk, ask, begin, leave, count } = await waiting(t);
    await begin("cli-1", "cli-2");
    const reason = new Error("the client has gone");
    const failed: unknown[] = [];
    for (const sid of ["cli-1", "cli-2"]) ask(one(sid)).promise.catch((error: unknown) => failed.push(error));
    for (const sid of ["cli-1", "cli-2"]) store.change(sid, "end", OVER);
    await turn();
    leave.abort(reason);
    store.change("cli-2", "begin", RUNS); // So there is still something to wait for.
    await disk.end();
    await disk.end();
    assert.deepEqual(failed, [reason, reason]);
    assert.deepEqual([count.listeners, count.timers], [0, 0]);
  });

  test("when paihuo ends", async (t) => {
    const { store, disk, ask, begin, ending, count } = await waiting(t);
    await begin("cli-1", "cli-2");
    const [stays, ends] = [ask(one("cli-1")), ask(several(["cli-2"]))];
    store.change("cli-2", "end", OVER);
    await turn();
    ending.abort();
    await disk.end();
    assert.deepEqual(await stays.promise, { status: 503, body: { error: "paihuo is stopping" } });
    assert.equal(bodyOf(ends.answer)["timed_out"], false); // Its turn is over, so it is told that.
    assert.deepEqual([count.listeners, count.timers], [0, 0]);
    assert.equal((await ask(one("cli-1")).promise).status, 503);
    assert.equal((await ask(one("cli-2")).promise).status, 200);
  });
});

test("200 waits cost a timer and a listener each, and nobody looks again without a reason", async (t) => {
  const { store, disk, clock, ask, begin, count } = await waiting(t);
  await begin("cli-1", "cli-2", "cli-3");
  const asked = Array.from({ length: 200 }, (_, n) => ask(n % 2 === 0 ? one(`cli-${(n % 3) + 1}`, 600) : several(["cli-1", "cli-2", "cli-3"], 600)));
  await turn();
  assert.deepEqual([count.listeners, count.timers, count.begun], [200, 200, 200]);
  const looks = count.looks;
  await clock.advance(590_000);
  store.change("other", "begin", RUNS);
  await disk.end();
  assert.deepEqual([count.listeners, count.begun, count.looks - looks], [200, 200, 1]); // That of change().
  const writes = disk.begun.length;
  for (const sid of ["cli-1", "cli-2", "cli-3"]) store.change(sid, "end", OVER);
  await disk.end();
  assert.ok(asked.every(({ answer }) => answer?.status === 200 && answer.body["timed_out"] === false));
  assert.deepEqual([count.listeners, count.timers, disk.begun.length - writes], [0, 0, 1]);
});
