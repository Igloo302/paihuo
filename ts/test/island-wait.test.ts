/** Waits for sessions of Vibe Island, and tasks of a batch in it. It tells nothing by itself, so all of that is a matter of when to ask again. */

import assert from "node:assert/strict";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import type { Answer, BatchQuestion, Caller, WaitQuestion } from "../src/core/core.ts";
import type { Said } from "../src/core/island-program.ts";
import { until } from "./help.ts";
import { FAILS, LATE, SID, me, says, withIsland } from "./island-help.ts";

const OTHER = "77777777-4b5a-4978-8a6b-9c0d1e2f3a4b";
const NONSENSE = says("not json");
const TROUBLE = { "it fails": FAILS, "it is slow": LATE, "it talks nonsense": NONSENSE };
const NOTHING = { duration_sec: null, process_exit_code: null };
const LOST = (why: string): string => `the turn is over, but its conclusion could not be fetched: wait again, or use show with extract=result (${why})`;

type Row = Record<string, unknown>;
const row = (activity: string | null, more: object = {}): object => ({ sid: SID, activity, ...more });
const rows = (...all: object[]): Said => says({ sessions: all });
const shown = (text: string): Said => says({ items: [{ text }] });
const rowsIn = ({ status, body }: Answer): Row[] => {
  assert.equal(status, 200, JSON.stringify(body));
  return JSON.parse(JSON.stringify(body["sessions"])) as Row[];
};

/** `sessions` and `show` give these answers one after the other; the last one again and again. */
async function island(t: TestContext, sessions: readonly Said[], shows: readonly Said[] = [shown("RESULT: well done")], registry: object | null = null) {
  const lists = { sessions: [...sessions], show: [...shows] };
  const place = await withIsland(t, ([what = ""]) => {
    if (what === "start") return says({ sid: SID });
    if (what !== "sessions" && what !== "show") return says("");
    return (lists[what].length > 1 ? lists[what].shift() : lists[what][0]) ?? FAILS;
  }, {}, registry);
  const { core, command, clock } = place;
  /** What somebody who waits has been told, and after how many seconds. */
  const wait = (question: WaitQuestion, caller = me) => asked(core.wait(caller, question));
  const asked = (promise: Promise<Answer>) => {
    const [found, began] = [{ promise, answer: null as Answer | null, seconds: 0 }, clock.now()];
    promise.then((answer) => Object.assign(found, { answer, seconds: (clock.now() - began) / 1000 }), () => undefined);
    return found;
  };
  const count = (what: string): number => command.asked.filter(([[first]]) => first === what).length;
  const batch = async (limit: number | null = null, more: Partial<BatchQuestion> = {}): Promise<string> => {
    const task = { target: "claude", text: "x", report: false, folder: null, model: null, effort: null };
    const { status, body } = await core.startBatch(me, { run: "b", tasks: [{ id: "t1", task, limit }], most: 4, timeout: null, ...more });
    assert.equal(status, 200, JSON.stringify(body));
    await until("it has begun", () => command.asked.length > 1);
    return "b";
  };
  return { ...place, lists, wait, asked, count, batch };
}

const one = (timeout: number, sid = SID): WaitQuestion => ({ sid, timeout });
const several = (timeout: number, ...sids: string[]): WaitQuestion => ({ sids: sids.length === 0 ? [SID] : sids, timeout, summary: true });
const run = (timeout: number, summary: boolean | null = null, name = "r"): WaitQuestion => ({ run: name, timeout, summary });
const RUN = { runs: { r: [{ sid: SID }, { sid: "cli-1" }] }, sessions: { [SID]: { target: "claude" }, "cli-1": { kind: "cli", target: "cli:x", expired: true, settled: true, activity: "done", result: "ours" } } };

describe("a wait", () => {
  test("asks every three seconds, and once more when its time is up", async (t) => {
    const said = { sid: SID, activity: "processing", ...NOTHING, attention: "permission" };
    for (const [question, body] of [[one(7), { ...said, timed_out: true }], [run(7), { run: "r", sessions: [said, { sid: "cli-1", activity: "done", ...NOTHING }], timed_out: true }]] as const) {
      const { wait, pass, count } = await island(t, [rows(row("processing", { attention: "permission" }))], [], RUN);
      const asked = wait(question);
      await pass(6.5);
      assert.deepEqual([asked.answer, count("sessions")], [null, 3]);
      await pass(1);
      assert.deepEqual([asked.answer?.body, asked.seconds, count("sessions")], [body, 7, 4]);
    }
  });

  test("is over when the turn is, also if that is at the last moment", async (t) => {
    const { wait, pass, lists } = await island(t, [rows(row("processing")), rows(row("processing")), rows(row("waiting_for_input", { duration_sec: 5 }))]);
    const first = wait(one(100, SID.slice(0, 6)));
    await pass(8);
    assert.deepEqual([first.seconds, first.answer?.body], [6, { sid: SID, activity: "waiting_for_input", timed_out: false, duration_sec: 5, process_exit_code: null }]);
    lists.sessions = [rows(row("processing")), rows(row("done"))];
    const short = wait(one(1));
    await pass(1.5);
    assert.deepEqual([short.seconds, short.answer?.body["timed_out"]], [1, false]);
  });

  test("for one session or a run ends with the first trouble", async (t) => {
    for (const [name, trouble] of Object.entries(TROUBLE)) {
      const { wait, pass } = await island(t, [rows(row("processing")), trouble], [], RUN);
      const waits = [wait(one(100)), wait(run(100))];
      await pass(3.5);
      const [status, error] = name === "it is slow" ? [504, "timeout"] : [502, "sessions failed"];
      for (const { answer, seconds } of waits) assert.deepEqual([answer?.status, answer?.body["error"], seconds], [status, error, 3], name);
    }
  });

  test("for several goes on in spite of it, and the others have their rows", async (t) => {
    for (const [name, trouble] of Object.entries(TROUBLE)) {
      const { wait, pass, command } = await island(t, [trouble, rows(row("processing")), trouble, trouble, rows(row("done"))], undefined, RUN);
      command.programs = "/sbin/launchd\n";
      const [short, long] = [wait(several(2, SID, "cli-1")), wait(run(100, true))];
      await pass(2.5);
      const [far, ours] = rowsIn(await short.promise);
      const error = "island not running";
      const { stderr, ...others } = far ?? {};
      assert.deepEqual(others, { sid: SID, activity: null, ...NOTHING, target: "claude", error, result: "", status: "failed" }, name);
      assert.equal(typeof stderr, "string");
      assert.deepEqual([ours?.["status"], short.answer?.body["timed_out"]], ["ok", true]);
      await pass(10);
      const [over] = rowsIn(await long.promise);
      assert.deepEqual([over, long.seconds], [{ sid: SID, activity: "done", ...NOTHING, target: "claude", result: "well done", status: "ok" }, 12], name);
    }
  });

  test("for several does not begin a look that would take longer than the rest of its time", async (t) => {
    const { wait, pass, count, command, clock } = await island(t, []);
    command.script = () => new Promise((resolve) => void clock.after(60_000, () => resolve(LATE)));
    const [short, long] = [wait(several(100)), wait(several(130))];
    await pass(60.5);
    const third = wait(several(1));
    await pass(63);
    assert.deepEqual([short.seconds, count("sessions")], [100, 2]);
    await pass(10);
    assert.deepEqual([long.seconds, long.answer?.body["timed_out"]], [130, true]);
    assert.deepEqual([third.seconds > 1, rowsIn(await third.promise)[0]?.["error"]], [true, "timeout"]);
  });

  test("for several looks again as before as soon as a slow answer was followed by a quick one", async (t) => {
    const { wait, pass, command, clock } = await island(t, []);
    let isSlow = true;
    command.script = () => {
      if (clock.now() >= 75_000) return rows(row("done"));
      if (!isSlow) return rows(row("processing"));
      isSlow = false;
      return new Promise((resolve) => void clock.after(60_000, () => resolve(LATE)));
    };
    const asked = wait({ sids: [SID], timeout: 130, summary: false });
    await pass(76);
    assert.equal(asked.seconds, 75);
  });

  test("for several says nothing of what a session needed before the trouble", async (t) => {
    const { wait, pass } = await island(t, [rows(row("processing", { attention: "permission", duration_sec: 5 })), FAILS]);
    const asked = wait(several(4));
    await pass(4);
    const trouble = { error: "sessions failed", stderr: "no app", result: "", status: "failed" };
    assert.deepEqual(rowsIn(await asked.promise), [{ sid: SID, activity: null, ...NOTHING, ...trouble }]);
  });

  test("for several does not ask again for a session that is over, whatever it does later", async (t) => {
    const other = (activity: string): object => row(activity, { sid: OTHER });
    const without = Array<Said>(6).fill(rows(other("processing"))); // For 15 seconds.
    for (const [first, activity, seconds] of [[[rows(row("done"), other("processing"))], "done", 6], [without, "missing", 21]] as const) {
      const { wait, pass } = await island(t, [...first, rows(row("processing"), other("processing")), rows(row("processing"), other("done"))]);
      const asked = wait({ sids: [SID, OTHER], timeout: 100, summary: false });
      await pass(seconds + 1);
      assert.deepEqual([rowsIn(await asked.promise).map((found) => found["activity"]), asked.seconds], [[activity, "done"], seconds]);
    }
  });

  test("for several is over if Vibe Island is not there any more", async (t) => {
    const { wait, pass, command } = await island(t, [rows(row("processing")), says("", { exit: 127, stderr: "none" })]);
    const asked = wait(several(100));
    await pass(1);
    command.hasGone = true;
    await pass(3);
    const [gone] = rowsIn(await asked.promise);
    assert.deepEqual([gone?.["activity"], gone?.["result"], asked.seconds], ["failed", "FAIL sessions failed", 3]);
  });

  test("does not give up a session that is missing for a moment, nor one that nobody could ask for", async (t) => {
    const none = rows(row("processing", { sid: OTHER }));
    const { wait, pass } = await island(t, [none, FAILS, FAILS, FAILS, FAILS, FAILS, FAILS, none, rows(row("done"))]);
    const asked = wait(several(100));
    await pass(26);
    assert.deepEqual([asked.seconds, rowsIn(await asked.promise)[0]?.["status"]], [24, "ok"]);

    const often = await island(t, [...Array<Said>(6).fill(rows(row("processing"))), none, rows(row("done"))]);
    const later = often.wait(several(100));
    await often.pass(22); // It was there for 15 seconds.
    assert.deepEqual([later.seconds, rowsIn(await later.promise)[0]?.["status"]], [21, "ok"]);
  });

  test("ends for a session that stays missing, and for one alone at once", async (t) => {
    const { wait, pass } = await island(t, [rows(row("processing", { sid: OTHER }))], [], RUN);
    const [alone, all, sids] = [wait(one(100)), wait(run(100)), wait(several(100))];
    await pass(16);
    assert.deepEqual([alone.answer, alone.seconds], [{ status: 404, body: { error: "sid not found" } }, 0]);
    assert.deepEqual([rowsIn(await all.promise)[0], all.seconds], [{ sid: SID, activity: "missing", ...NOTHING }, 15]);
    const missing = { sid: SID, activity: "missing", ...NOTHING, target: "claude", result: "", status: "failed" };
    assert.deepEqual([rowsIn(await sids.promise)[0], sids.answer?.body["timed_out"]], [missing, false]);
  });

  test("never gets an answer from before it began: it may come after a message", async (t) => {
    const { wait, pass, count, command, clock } = await island(t, []);
    let number = 0;
    command.script = () => {
      const said = rows(row("done", { duration_sec: (number += 1) }));
      return new Promise((resolve) => void clock.after(1000, () => resolve(said)));
    };
    const first = [wait(one(100)), wait(one(100))];
    await pass(0.5);
    const later = [wait(one(100)), wait(one(100))];
    await pass(2.5);
    assert.deepEqual([...first, ...later].map(({ answer }) => answer?.body["duration_sec"]), [1, 1, 2, 2]);
    assert.equal(count("sessions"), 2);
  });

  test("does not get the mistake that somebody else has met", async (t) => {
    const { wait, pass, command, clock } = await island(t, []);
    const fault = new Error("a mistake of ours");
    command.script = async () => {
      command.script = () => rows(row("done"));
      await new Promise<void>((resolve) => void clock.after(1000, resolve));
      throw fault;
    };
    const first = assert.rejects(wait(one(100)).promise, fault);
    await pass(0.5);
    const second = wait(one(100));
    await pass(1);
    await first;
    assert.equal(second.answer?.body["activity"], "done");
  });

  test("ends when its client leaves and when paihuo ends, although Vibe Island has not answered", async (t) => {
    const { wait, pass, command, core } = await island(t, []);
    command.script = () => new Promise(() => undefined);
    const leaves = new AbortController();
    const caller: Caller = { ...me, gone: leaves.signal };
    const gone = [one(100), several(100)].map((question) => wait(question, caller).promise);
    const stays = [one(100), several(100)].map((question) => wait(question));
    await pass(1);
    leaves.abort(new Error("the client has gone"));
    for (const promise of gone) await assert.rejects(promise, /the client has gone/);
    core.giveUp();
    for (const { promise } of stays) assert.deepEqual(await promise, { status: 503, body: { error: "paihuo is stopping" } });
  });

  // The clock stands still, so nobody can have waited for his time or for Vibe Island.
  test("ends in the same way while somebody looks for its conclusion", async (t) => {
    const never = (): Promise<null> => new Promise(() => undefined);
    for (const isBatch of [false, true]) {
      const { wait, pass, command, count, batch, lists, core } = await island(t, [rows(row("done"))], [FAILS]);
      const question = isBatch ? run(100, null, await batch()) : several(100);
      if (isBatch) await pass(11); // Its conclusion did not come, so whoever waits asks once more.
      const [{ script: usual }, before] = [command, count("show")];
      command.script = (words, limits) => (words[0] === "show" ? never() : usual(words, limits));
      const leaves = new AbortController();
      const gone = wait(question, { ...me, gone: leaves.signal }).promise;
      await until("somebody asks for it", () => count("show") > before);
      leaves.abort(new Error("the client has gone"));
      await assert.rejects(gone, /the client has gone/);

      command.script = usual;
      lists.show = [FAILS];
      const stays = wait(question).promise;
      await until("it was not there", () => count("show") > before + 1);
      core.giveUp();
      const [lost] = rowsIn(await stays);
      assert.deepEqual([lost?.["activity"], lost?.["error"]], ["done", LOST("show failed")]);
    }
  });
});

describe("the conclusion of a turn that is over", () => {
  const over = [rows(row("done"))];

  test("is asked for again if something was wrong", async (t) => {
    for (const [name, trouble] of Object.entries(TROUBLE)) {
      const { wait, pass, count } = await island(t, over, [trouble, trouble, shown("RESULT: FAIL on purpose")]);
      const asked = wait(several(1));
      await pass(3);
      assert.deepEqual([rowsIn(await asked.promise)[0], asked.seconds, count("show")], [{ ...row("done"), ...NOTHING, result: "FAIL on purpose", status: "failed" }, 2, 3], name);
    }
  });

  test("may not be there, and then the turn is not a good one", async (t) => {
    for (const [name, trouble] of Object.entries(TROUBLE)) {
      const { wait, pass, batch, lists, count } = await island(t, over, [trouble]);
      const label = await batch();
      const [sids, all] = [wait(several(1)), wait(run(100, null, label))];
      await pass(11);
      for (const asked of [sids, all]) {
        const [lost] = rowsIn(await asked.promise);
        assert.deepEqual([lost?.["activity"], lost?.["status"], lost?.["result"], lost?.["error"]], ["done", "failed", "", LOST(name === "it is slow" ? "timeout" : "show failed")], name);
        assert.deepEqual([asked.seconds, asked.answer?.body["timed_out"]], [9, false]);
      }
      // The next one who waits for the batch asks once more, but not for long.
      const again = wait(run(4, false, label));
      await pass(5);
      assert.deepEqual([rowsIn(await again.promise)[0]?.["result"], again.seconds], ["", 4]);
      await pass(10);
      lists.show = [shown("RESULT: FAIL on purpose")];
      const last = wait(run(100, null, label));
      await pass(1);
      const found = { id: "t1", sid: SID, target: "claude", activity: "done", status: "failed", result: "FAIL on purpose", ...NOTHING };
      assert.deepEqual([rowsIn(await last.promise)[0], last.seconds], [found, 0]);
      // From then on it is known.
      const before = count("show");
      assert.deepEqual([rowsIn(await wait(run(100, null, label)).promise)[0], count("show")], [found, before]);
    }
  });

  test("is asked for once more, but not that of a later turn that still runs", async (t) => {
    const { wait, pass, batch, lists } = await island(t, over, [FAILS]);
    const label = await batch();
    await pass(11);
    [lists.sessions, lists.show] = [[rows(row("processing"))], [shown("RESULT: of the later turn")]];
    const during = wait(run(60, null, label));
    await pass(11);
    const [lost] = rowsIn(await during.promise);
    assert.deepEqual([lost?.["activity"], lost?.["status"], lost?.["error"], during.seconds], ["done", "failed", LOST("show failed"), 10]);
    lists.sessions = [rows(row("done"))];
    assert.equal(rowsIn(await wait(run(60, null, label)).promise)[0]?.["result"], "of the later turn");
  });

  test("of many turns is asked for by no more than four commands at the same time", async (t) => {
    const { pass, command, wait, clock } = await island(t, []);
    const sids = Array.from({ length: 6 }, (_, n) => `isl-${n}`);
    let [now, most] = [0, 0];
    command.script = async ([what]) => {
      if (what === "sessions") return rows(...sids.map((sid) => row("done", { sid })));
      most = Math.max(most, (now += 1));
      await new Promise<void>((resolve) => void clock.after(1000, resolve));
      now -= 1;
      return shown("RESULT: well done");
    };
    const asked = wait(several(1, ...sids));
    await pass(3);
    assert.deepEqual([rowsIn(await asked.promise).map(({ result }) => result), most, asked.seconds], [Array(6).fill("well done"), 4, 2]);
  });

  test("is not told if a message has gone out meanwhile, also of those turns that are asked for last", async (t) => {
    const { pass, command, wait, clock, core } = await island(t, []);
    const sids = Array.from({ length: 5 }, (_, n) => `isl-00${n}-of-five`);
    command.script = async ([what]) => {
      if (what === "sessions") return rows(...sids.map((sid) => row("done", { sid })));
      if (what === "show") await new Promise<void>((resolve) => void clock.after(1000, resolve));
      return shown("RESULT: well done");
    };
    for (const names of [sids, sids.map((sid) => sid.slice(0, 7))]) {
      const asked = wait(several(1, ...names));
      await pass(0.5);
      for (const sid of [sids[0], sids[4]]) await core.send(me, { sid: sid ?? "", text: "more" });
      await pass(3);
      assert.deepEqual(rowsIn(await asked.promise).map(({ status }) => status), ["failed", "ok", "ok", "ok", "failed"]);
    }
  });

  test("of many turns is asked for no longer than that of one, if none of them comes", async (t) => {
    const { pass, command, wait } = await island(t, []);
    const sids = Array.from({ length: 9 }, (_, n) => `isl-00${n}`);
    command.script = ([what]) => (what === "sessions" ? rows(...sids.map((sid) => row("done", { sid }))) : FAILS);
    const asked = wait(several(1, ...sids));
    await pass(30);
    assert.deepEqual([asked.seconds, rowsIn(await asked.promise).map(({ error }) => error)], [9, Array(9).fill(LOST("show failed"))]);
  });

  test("that does not come makes no wait longer", async (t) => {
    const { wait, pass, command, core } = await island(t, []);
    const sids = [SID, OTHER];
    command.script = ([what]) => {
      if (what === "start") return says({ sid: sids.shift() });
      return what === "sessions" ? rows(row("done"), row("processing", { sid: OTHER })) : FAILS;
    };
    const task = { target: "claude", text: "x", report: false, folder: null, model: null, effort: null };
    await core.startBatch(me, { run: "b", tasks: ["a", "b"].map((id) => ({ id, task, limit: null })), most: 2, timeout: null });
    await until("both have begun", async () => rowsIn(await core.wait(me, run(0, null, "b"))).every(({ status }) => status !== "queued"));
    await pass(12);
    const asked = wait(run(12, null, "b"));
    await pass(13);
    assert.deepEqual([asked.seconds, rowsIn(await asked.promise).map(({ status }) => status)], [12, ["failed", "running"]]);
  });

  test("is none if there is no such line", async (t) => {
    const { wait, pass, count } = await island(t, over, [shown("fine")]);
    const asked = [wait(several(1)), wait({ sids: [SID], timeout: 1, summary: false })];
    await pass(1);
    const bodies = await Promise.all(asked.map(({ promise }) => promise));
    assert.deepEqual(bodies.map((answer) => rowsIn(answer)[0]), [{ ...row("done"), ...NOTHING, result: "", status: "ok" }, { ...row("done"), ...NOTHING }]);
    assert.equal(count("show"), 1); // Without a summary nobody wants it.
  });
});

describe("a task of a batch", () => {
  test("says what it needs while it runs, and has its conclusion at the end", async (t) => {
    const needs = row("processing", { attention: "permission" });
    const { wait, pass, batch } = await island(t, [rows(needs), rows(needs), rows(row("processing", { attention: "" })), rows(row("done", { duration_sec: 7.5, attention: ["x"] }))]);
    const label = await batch();
    const [first, second] = [wait(run(5, null, label)), wait(run(7, null, label))];
    await pass(5.5);
    const running = { id: "t1", sid: SID, target: "claude", activity: "processing", status: "running", result: "", process_exit_code: null };
    assert.deepEqual(rowsIn(await first.promise)[0], { ...running, duration_sec: { value: 5 }, attention: "permission" });
    assert.match(String(first.answer?.body["summary"]), /attention: permission$/);
    await pass(2);
    assert.deepEqual(rowsIn(await second.promise)[0], { ...running, duration_sec: { value: 7 } });
    const last = wait(run(100, null, label));
    await pass(3);
    assert.deepEqual(rowsIn(await last.promise)[0], { ...running, activity: "done", status: "ok", result: "well done", duration_sec: { value: 7.5 }, attention: ["x"] });
  });

  test("has failed after half a minute without a good answer, and not before", async (t) => {
    for (const [name, trouble] of Object.entries(TROUBLE)) {
      const good = rows(row("processing"));
      const { wait, pass, batch } = await island(t, [good, ...Array<Said>(9).fill(trouble), good, trouble]);
      const asked = wait(run(100, null, await batch()));
      await pass(62);
      assert.equal(asked.answer, null); // 27 seconds of trouble, a good answer, and 27 more.
      await pass(3);
      const why = { "it fails": "no app", "it is slow": "island timeout", "it talks nonsense": "failed to parse sessions" }[name];
      const [failed] = rowsIn(await asked.promise);
      assert.deepEqual([failed?.["activity"], failed?.["error"], failed?.["result"], asked.seconds], ["failed", why, `FAIL ${why}`, 63], name);
    }
  });

  test("is missing if its session stays away, and is stopped when its time is over", async (t) => {
    const { wait, pass, batch } = await island(t, [rows()]);
    const asked = wait(run(100, null, await batch()));
    await pass(16);
    const [missing] = rowsIn(await asked.promise);
    assert.deepEqual([missing?.["activity"], missing?.["result"], asked.seconds], ["missing", "FAIL sid not found", 15]);

    for (const [list, needs] of [[rows(row("processing", { attention: "permission" })), "permission"], [FAILS, undefined]] as const) {
      const other = await island(t, [list]);
      const late = other.wait(run(100, null, await other.batch(4)));
      await other.pass(5);
      const [row] = rowsIn(await late.promise);
      assert.deepEqual([row?.["status"], row?.["result"], row?.["duration_sec"], row?.["attention"], late.seconds], ["timed_out", "FAIL task timeout after 4s", { value: 4 }, needs, 4]);
      assert.deepEqual(other.command.asked.at(-1), [["stop", SID], 60]);
      assert.equal(other.count("sessions"), 3); // The last one when its time is up.
    }
  });

  test("does not wait for the one before it: there is no line for places", async (t) => {
    const { batch, command } = await island(t, []);
    command.script = () => new Promise(() => undefined);
    const task = { target: "claude", text: "x", report: false, folder: null, model: null, effort: null };
    await batch(null, { tasks: ["a", "b", "c"].map((id) => ({ id, task, limit: null })), most: 2 }); // The clock stands still.
    assert.deepEqual(command.asked.map(([[what]]) => what), ["start", "start"]);
  });

  test("does not hold up the end of paihuo", async (t) => {
    for (const [name, script] of Object.entries({ "it runs": rows(row("processing")), "it does not answer": null, "it has no conclusion": rows(row("done")) })) {
      const { wait, pass, batch, core, command } = await island(t, [script ?? FAILS], [FAILS]);
      const { script: usual } = command;
      if (script === null) command.script = (words, limits) => (words[0] === "sessions" ? new Promise(() => undefined) : usual(words, limits));
      const asked = wait(run(100, null, await batch()));
      await pass(1);
      const before = command.asked.length;
      await core.stopAgents();
      const [ended] = rowsIn(await asked.promise);
      const expected = name === "it has no conclusion" ? ["done", LOST("show failed")] : ["failed", "paihuo stopped"];
      assert.deepEqual([ended?.["activity"], ended?.["error"]], expected, name);
      assert.equal(command.asked.length, before, name); // The session goes on: nobody has asked for its end.
    }
  });
});
