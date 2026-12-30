import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { getEventListeners, getMaxListeners } from "node:events";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";

import {
  HandClock, SystemClock, createdSeconds, endForAll, firstOf, sleep, spentSeconds, systemClock, unlessEnded, utcStamp, within,
} from "../src/os/clock.ts";
import type { Clock } from "../src/os/clock.ts";
import { asNumber, isJsonObject, parseJson, writeJson } from "../src/os/json.ts";
import type { JsonValue } from "../src/os/json.ts";
import { VECTORS_FILE, helper, vectors } from "./help.ts";

const MODULE = JSON.stringify(join(import.meta.dirname, "../src/os/clock.ts"));
const HOUR = 3_600_000;

describe("time stamps", () => {
  test("createdAt in all its forms", () => {
    const all = parseJson(readFileSync(VECTORS_FILE, "utf8")); // It has a number that JSON.parse() rounds.
    assert.ok(isJsonObject(all));
    const created = all.get("created") as readonly JsonValue[];
    assert.ok(created.length > 40);
    for (const row of created) {
      assert.ok(isJsonObject(row));
      const [value, seconds] = [row.get("value"), row.get("seconds")];
      assert.equal(createdSeconds(value), asNumber(seconds), writeJson(value ?? null));
    }
    for (const bad of [undefined, Number.NaN, Number.POSITIVE_INFINITY]) assert.equal(createdSeconds(bad), null);
  });

  test("the stamp of a moment", () => {
    for (const { stamp, seconds } of vectors.moments) {
      assert.equal(utcStamp(seconds * 1000), stamp);
      assert.equal(utcStamp(seconds * 1000 + 999), stamp);
    }
  });

  test("seconds with one digit", () => {
    for (const { seconds, said } of vectors.spent) assert.equal(spentSeconds(seconds * 1000), said, String(seconds));
  });
});

describe("the clock of the system", () => {
  test("a long gap is sleep and does not count", () => {
    let raw = 5000;
    const clock = new SystemClock(() => raw);
    const began = clock.now();
    for (let n = 0; n < 40; n += 1) {
      raw += 250;
      clock.now();
    }
    assert.equal(clock.now() - began, 10_000);
    raw += 8 * HOUR;
    const slept = clock.now() - began - 10_000;
    assert.ok(slept >= 0 && slept <= 500, String(slept));
    raw += 1000; // A busy computer may be late too.
    assert.equal(clock.now() - began, 10_000 + slept + 1000);
  });

  test("a process that stood still for a while", async (t) => {
    const script = `
      import { systemClock as clock } from ${MODULE};
      const began = clock.now(), real = performance.now();
      const say = (what) => console.log(JSON.stringify([what, clock.now() - began, performance.now() - real]));
      clock.after(1500, () => { say("timer"); process.exit(); });
      say("began");`;
    const other = helper(t, process.execPath, ["--input-type=module", "-e", script]);
    await other.line();
    await new Promise((resolve) => setTimeout(resolve, 300));
    process.kill(other.pid, "SIGSTOP");
    await new Promise((resolve) => setTimeout(resolve, 2500));
    process.kill(other.pid, "SIGCONT");
    const [what, own, real] = JSON.parse(await other.line()) as [string, number, number];
    assert.equal(what, "timer");
    assert.ok(own >= 1500, `${own} of ${real} ms`);
    assert.ok(real - own > 2000, `${own} of ${real} ms`); // The gap was taken off.
  });

  test("it does not keep a program running", () => {
    const script = `import { systemClock } from ${MODULE}; systemClock.now(); systemClock.after(10, () => console.log("x"));`;
    const done = spawnSync(process.execPath, ["--input-type=module", "-e", script], { encoding: "utf8", timeout: 20_000 });
    assert.deepEqual([done.status, done.stdout], [0, "x\n"]);
  });

  test("timers", async (t) => {
    const seen: string[] = [];
    const warn = (warning: Error): void => void seen.push(warning.name);
    process.on("warning", warn);
    t.after(() => process.off("warning", warn));
    const began = systemClock.now();
    const cancel = systemClock.after(20, () => seen.push("cancelled"));
    systemClock.after(40, () => seen.push("late"));
    systemClock.after(-5, () => seen.push("at once"));
    // More than a timer of Node can hold: that one would ring at once, again and again, with a warning.
    const far = systemClock.after(30 * 24 * HOUR, () => seen.push("far"));
    cancel();
    cancel();
    await sleep(systemClock, 80);
    far();
    assert.deepEqual(seen, ["at once", "late"]);
    assert.ok(systemClock.now() - began >= 80);
    assert.ok(Math.abs(systemClock.date() - Date.now()) < 1000);
  });
});

describe("a clock that is moved by hand", () => {
  test("timers ring in their order, and time stands still in between", async () => {
    const clock = new HandClock(Date.UTC(2026, 0, 2));
    const seen: (readonly [string, number])[] = [];
    const note = (what: string) => (): void => void seen.push([what, clock.now()]);
    clock.after(30, note("third"));
    clock.after(10, note("first"));
    clock.after(10, note("second"));
    clock.after(20, note("cancelled"))();
    clock.after(31, note("not yet"));
    await clock.advance(30);
    assert.deepEqual(seen, [["first", 10], ["second", 10], ["third", 30]]);
    assert.equal(clock.now(), 30);
    assert.equal(utcStamp(clock.date()), "2026-01-02T00:00:00Z");
    await clock.advance(1000);
    assert.equal(seen.at(-1)?.[0], "not yet");
    assert.equal(utcStamp(clock.date()), "2026-01-02T00:00:01Z");
  });

  test("a loop that sleeps goes on", async () => {
    const clock = new HandClock();
    const looks: number[] = [];
    const loop = (async () => {
      while (clock.now() < 100) {
        looks.push(clock.now());
        await sleep(clock, 20);
      }
    })();
    await clock.advance(1000);
    await loop;
    assert.deepEqual(looks, [0, 20, 40, 60, 80]);
  });

  test("a promise and a limit for it", async () => {
    const clock = new HandClock();
    assert.equal(await within(clock, 10, Promise.resolve("in time")), "in time");
    await assert.rejects(within(clock, 10, Promise.reject(new Error("broken"))), { message: "broken" });
    const late = within(clock, 10, new Promise(() => undefined));
    await clock.advance(10);
    assert.equal(await late, undefined);
  });

  test("a signal ends a wait and a pause, also if it has come before", async () => {
    const [clock, end, other] = [new HandClock(), new AbortController(), new AbortController()];
    const never = new Promise<number>(() => undefined);
    assert.equal(await unlessEnded([end.signal], Promise.resolve(5)), 5);
    await assert.rejects(unlessEnded([end.signal], Promise.reject(new Error("no"))), /no/);
    let paused = "no";
    void sleep(clock, 100).then(() => (paused = "yes"));
    await clock.advance(99);
    assert.equal(paused, "no");
    await clock.advance(1);
    assert.equal(paused, "yes");
    const waits = [unlessEnded([other.signal, end.signal], never), sleep(clock, 100, end.signal)];
    end.abort();
    assert.deepEqual(await Promise.all(waits), [undefined, undefined]);
    assert.deepEqual(await Promise.all([unlessEnded([end.signal], never), sleep(clock, 100, end.signal)]), [undefined, undefined]);
    // The signal for the end of paihuo is there for as long as paihuo.
    assert.deepEqual([end, other].map(({ signal }) => getEventListeners(signal, "abort").length), [0, 0]);
  });

  test("while the computer sleeps, only the date goes on", async () => {
    const clock = new HandClock(0);
    let rang = false;
    clock.after(100, () => (rang = true));
    clock.sleepFor(HOUR);
    await clock.advance(50);
    assert.deepEqual([clock.now(), clock.date(), rang], [50, HOUR + 50, false]);
  });
});

test("any number may listen to the signal that ends all waits", () => {
  assert.equal(getMaxListeners(endForAll().signal), 0);
});

test("a sleep ends with its signal, and leaves nothing behind", async () => {
  const [clock, end] = [new HandClock(), new AbortController()];
  const calls: string[] = [];
  const counted: Clock = { now: () => clock.now(), date: () => clock.date(), after: (ms, call) => {
    const callOff = clock.after(ms, call);
    calls.push(`after ${ms}`);
    return () => (calls.push("off"), callOff());
  } };
  const [early, late] = [sleep(counted, 5000, end.signal), sleep(counted, 10)];
  await clock.advance(10);
  await late;
  end.abort();
  await early;
  assert.deepEqual([clock.now(), calls], [10, ["after 5000", "after 10", "off", "off"]]);
  await sleep(counted, 5000, end.signal);
  assert.equal(calls.length, 4);
});

test("the first of several signals counts, and nobody listens to them any more after that", () => {
  const [one, two] = [new AbortController(), new AbortController()];
  const { signal, drop } = firstOf(one.signal, two.signal);
  const other = firstOf(one.signal, two.signal);
  other.drop();
  assert.equal(signal.aborted, false);
  two.abort();
  assert.deepEqual([signal.aborted, other.signal.aborted, firstOf(one.signal, two.signal).signal.aborted], [true, false, true]);
  drop();
});
