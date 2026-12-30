import assert from "node:assert/strict";
import * as fs from "node:fs";
import { describe, test } from "node:test";

import type { Change } from "../src/core/bus.ts";
import { Store } from "../src/core/store.ts";
import { HandClock } from "../src/os/clock.ts";
import { Float, parseJson, writeJson } from "../src/os/json.ts";
import type { JsonObject } from "../src/os/json.ts";
import { Queue } from "../src/os/queue.ts";
import { installation } from "./core-help.ts";
import { python, usedMemory } from "./help.ts";
import { full, handStore, turn } from "./store-help.ts";

const session = (text: string, sid: string): unknown =>
  (JSON.parse(text || "{}") as { sessions?: Record<string, unknown> }).sessions?.[sid];
const shown = (entry: JsonObject | undefined): string | undefined => entry && writeJson(entry);

describe("a session", () => {
  test("is changed in one way only", async (t) => {
    const { store } = await handStore(t, { runs: {}, sessions: { a: { list: [{ x: [1] }], n: 1 } } });
    const entry = store.get("a");
    assert.ok(entry);
    const map = entry as unknown as Map<string, unknown>;
    const list = entry.get("list") as unknown as { x: number }[];
    const inner = list[0] as unknown as Map<string, number[]>;
    for (const attempt of [
      () => map.set("n", 2),
      () => map.delete("n"),
      () => map.clear(),
      () => list.push({ x: 1 }),
      () => inner.set("x", []),
      () => inner.get("x")?.push(2),
      () => Object.assign(map, { odd: 1 }),
    ]) {
      assert.throws(attempt, TypeError);
    }
    // What the caller keeps is no way in either.
    const given = [new Map([["x", 1]])];
    const after = store.change("a", "progress", { given });
    given[0]?.set("x", 2);
    given.length = 0;
    assert.equal(shown(after), '{"list": [{"x": [1]}], "n": 1, "given": [{"x": 1}]}');
    assert.equal(shown(entry), '{"list": [{"x": [1]}], "n": 1}');
    assert.equal(store.get("a"), after);
  });

  test("gets new values in old places, as in Python", async (t) => {
    const { store } = await handStore(t, { runs: {}, sessions: { a: { x: 1, later: [1], y: 2 } } });
    assert.equal(shown(store.change("a", "end", { y: 3, z: 4, x: null })), '{"x": null, "later": [1], "y": 3, "z": 4}');
  });

  test("has to be there, but for its first turn", async (t) => {
    const { store, disk } = await handStore(t, { runs: {}, sessions: { odd: "text" } });
    for (const sid of ["none", "odd", "toString", "__proto__"]) {
      assert.equal(store.change(sid, "end", { activity: "done" }), undefined);
      assert.equal(store.get(sid), undefined);
    }
    assert.deepEqual([...store.sids()], ["odd"]);
    assert.deepEqual([...store.entries()], []);
    await store.saved();
    assert.equal(disk.begun.length, 1);
  });

  test("a value that is in no JSON is refused at once, and not when it is written", async (t) => {
    const { store } = await handStore(t, { runs: {}, sessions: { a: { x: 1 } } });
    for (const bad of [NaN, new Float(Infinity), [new Map([["x", -Infinity]])]]) {
      assert.throws(() => store.change("a", "progress", { bad }), RangeError);
    }
    assert.equal(shown(store.get("a")), '{"x": 1}');
  });
});

test("a short text in an entry does not keep the long one in memory that it was cut out of", async (t) => {
  const { store } = await handStore(t);
  const before = usedMemory();
  for (let n = 0; n < 50; n += 1) {
    const log = `RESULT: the task with the number ${n} is done\n${"x".repeat(4_000_000)}`;
    store.change(`cli-${n}`, "begin", { result: log.slice(8, 48), files: [log.slice(0, 40)] });
  }
  assert.ok(usedMemory() - before < 20_000_000, `${usedMemory() - before}`); // Of 200 MB.
  assert.match(String(store.get("cli-49")?.get("result")), /^the task with the number 49 /);
  assert.equal(store.change("cli-1", "progress", { half: "\ud83d and more words" })?.get("half"), "\ud83d and more words");
});

describe("a run", () => {
  test("gets the sessions that begin with its name", async (t) => {
    const { store, disk } = await handStore(t, { runs: { odd: "text", r: ["old"] }, sessions: {} });
    const begin = (sid: string, run: string | null) => store.change(sid, "begin", { target: "cli:x", run, at: "now" });
    begin("a", "r");
    begin("b", "odd");
    begin("c", null);
    begin("d", "__proto__");
    begin("e", "r");
    store.change("a", "begin", { activity: "processing" }); // The next turn is no new session.
    assert.deepEqual(["r", "odd", "__proto__", "none"].map((run) => store.run(run)), [["old", "a", "e"], ["b"], ["d"], []]);
    await disk.end();
    assert.equal(
      writeJson((parseJson(disk.text) as JsonObject).get("runs") ?? null),
      '{"odd": [{"sid": "b", "at": "now"}], "r": ["old", {"sid": "a", "at": "now"}, {"sid": "e", "at": "now"}], ' +
        '"__proto__": [{"sid": "d", "at": "now"}]}',
    );
  });

  test("gets one that begins elsewhere, also if its name has come before", async (t) => {
    const { store, disk } = await handStore(t);
    for (const run of ["one", "two", "two"]) store.change("isl-1", "elsewhere", { target: "claude", run });
    await disk.end();
    assert.deepEqual([store.run("one"), store.run("two"), store.get("isl-1")?.get("run")], [["isl-1"], ["isl-1"], "two"]);
    assert.deepEqual([store.isRunning("isl-1"), store.turnOf("isl-1")], [false, 0]);
  });

  test("loses those that are removed, and goes with the last one", async (t) => {
    const item = (sid: string) => ({ sid, at: "now" });
    const runs = { r: [item("a"), item("b"), "a", ["a"], null], alone: ["a"], empty: [], text: "a", two: [item("b")] };
    const { store, disk } = await handStore(t, { runs, sessions: { a: {}, b: {}, c: "text" } });
    const seen: unknown[] = [];
    store.on(({ sid, why, before, after }) => seen.push([sid, why, shown(before), after]));
    store.remove(new Set(["a", "none"]));
    await disk.end();
    const left = { r: [item("b"), ["a"], null], empty: [], text: "a", two: [item("b")] };
    assert.deepEqual(JSON.parse(disk.text), { runs: left, sessions: { b: {}, c: "text" } });
    assert.deepEqual(seen, [["a", "remove", "{}", undefined]]);
    store.remove(new Set(["none"]));
    await store.saved();
    assert.equal(disk.begun.length, 2, "written without a reason");
  });
});

describe("the writer", () => {
  test("puts together what comes while it writes, and tells each one when it is on the disk", async (t) => {
    const { store, disk } = await handStore(t);
    const done: string[] = [];
    const change = (sid: string): void => {
      store.change(sid, "begin", { sid });
      void store.saved().then(() => done.push(sid));
    };
    change("a");
    change("b");
    await turn();
    assert.equal(disk.begun.length, 2); // The first one was that of the start.
    change("c");
    change("d");
    await turn();
    assert.deepEqual(done, []);
    await disk.end();
    assert.deepEqual(done, ["a", "b"]);
    assert.deepEqual([session(disk.text, "b"), session(disk.text, "c")], [{ sid: "b" }, undefined]);
    change("e");
    await disk.end();
    assert.deepEqual(done, ["a", "b", "c", "d"]);
    await disk.end();
    assert.deepEqual(done, ["a", "b", "c", "d", "e"]);
    assert.deepEqual([disk.begun.length, disk.isBusy], [4, false]);
    await store.saved(); // Nothing is new, so nothing is written.
    assert.equal(disk.begun.length, 4);
  });

  test("writes also what nobody waits for", async (t) => {
    const { store, disk } = await handStore(t);
    store.change("a", "begin", { x: 1 });
    await disk.end();
    assert.deepEqual(session(disk.text, "a"), { x: 1 });
  });

  test("a full disk: who waits is told, the change stays and is written later", async (t) => {
    const { store, disk, clock, said } = await handStore(t, { runs: {}, sessions: { a: { x: 1 } } });
    store.change("a", "end", { x: 2 });
    const saved = assert.rejects(store.saved(), { code: "ENOSPC" });
    await disk.end(full());
    await saved;
    assert.deepEqual([shown(store.get("a")), session(disk.text, "a"), disk.isBusy], ['{"x": 2}', { x: 1 }, false]);
    await clock.advance(14_999);
    assert.equal(disk.isBusy, false);
    await clock.advance(1);
    await disk.end(full());
    await clock.advance(15_000);
    await disk.end();
    assert.deepEqual(session(disk.text, "a"), { x: 2 });
    assert.deepEqual(said, ["cannot save registry.json: [Errno 28] No space left on device; it will be tried again"]);
    await clock.advance(60_000);
    assert.equal(disk.isBusy, false);
    // The next trouble is told again.
    store.change("a", "end", { x: 3 });
    await disk.end(full());
    assert.equal(said.length, 2);
  });

  test("the next change takes along what could not be saved", async (t) => {
    const { store, disk, clock } = await handStore(t, { runs: {}, sessions: { a: { x: 1 }, b: { x: 1 } } });
    store.change("a", "end", { x: 2 });
    await disk.end(full());
    store.change("b", "end", { x: 2 });
    const saved = store.saved();
    await disk.end();
    await saved;
    assert.deepEqual([session(disk.text, "a"), session(disk.text, "b")], [{ x: 2 }, { x: 2 }]);
    await clock.advance(60_000);
    assert.equal(disk.isBusy, false, "the timer was not called off");
  });

  test("a change that comes while a write fails gets a try of its own", async (t) => {
    const { store, disk } = await handStore(t);
    store.change("a", "begin", { x: 1 });
    const first = assert.rejects(store.saved(), { code: "ENOSPC" });
    await turn();
    store.change("b", "begin", { x: 1 });
    const second = store.saved();
    await disk.end(full());
    await first;
    await disk.end();
    await second;
    assert.deepEqual([session(disk.text, "a"), session(disk.text, "b")], [{ x: 1 }, { x: 1 }]);
  });

  test("at the end it writes what is left, and tries no more", async (t) => {
    const { store, disk, clock, said } = await handStore(t);
    store.change("a", "begin", { x: 1 });
    const ended = store.end();
    await disk.end();
    await ended;
    assert.deepEqual(session(disk.text, "a"), { x: 1 });
    store.change("a", "end", { x: 2 });
    const failed = store.end();
    await disk.end(full());
    await failed;
    await clock.advance(60_000);
    assert.equal(disk.isBusy, false);
    assert.equal(said.length, 1);
  });

  test("on a real disk", async (t) => {
    const { registry, clock, say, readRegistry } = installation(t, null);
    const store = await Store.open(registry, { clock, say });
    await store.saved(); // As with Python, the file is there after the first start.
    assert.equal(readRegistry(), '{\n  "runs": {},\n  "sessions": {}\n}\n');
    assert.equal(fs.statSync(registry).mode & 0o777, 0o600);
    store.change("a", "begin", { run: "r", at: "now", duration_sec: new Float(3) });
    await store.saved();
    const script = "import json, sys; d = json.load(open(sys.argv[1])); print(json.dumps(d, ensure_ascii=False, indent=2))";
    assert.equal(readRegistry(), python(script, registry));
    assert.match(readRegistry(), /"duration_sec": 3\.0\n/);
    assert.equal(shown((await Store.open(registry, { clock, say })).get("a")), shown(store.get("a")));
  });
});

describe("a change that counts only if it is saved", () => {
  test("is there and told when it is on the disk", async (t) => {
    const { store, disk } = await handStore(t);
    const recorded = store.record("a", "begin", { run: "r", at: "now" });
    let isDone = false;
    void recorded.then(() => (isDone = true));
    await turn();
    assert.equal(isDone, false);
    await disk.end();
    assert.equal(shown(await recorded), '{"run": "r", "at": "now"}');
    assert.equal(await store.record("none", "archive", { archived: true }), undefined);
  });

  test("a new session is gone again, and its run with it", async (t) => {
    const { store, disk, clock } = await handStore(t, { runs: { old: ["x"] }, sessions: {} });
    const failed = Promise.all([
      assert.rejects(store.record("a", "begin", { run: "r", at: "now" }), { code: "ENOSPC" }),
      assert.rejects(store.record("b", "begin", { run: "old", at: "now" }), { code: "ENOSPC" }),
    ]);
    await disk.end(full());
    await failed;
    await clock.advance(15_000);
    await disk.end();
    assert.deepEqual([[...store.sids()], store.run("r"), store.run("old")], [[], [], ["x"]]);
    assert.deepEqual(JSON.parse(disk.text), { runs: { old: ["x"] }, sessions: {} });
    assert.equal(store.isRunning("a"), false);
  });

  test("an old one is as before, but for what somebody else has changed since", async (t) => {
    const { store, disk, clock } = await handStore(t, { runs: {}, sessions: { a: { x: 1, y: 1, z: 1 } } });
    const seen: string[] = [];
    store.on(({ why, before, after }) => seen.push(`${why} ${shown(before)} ${shown(after)}`));
    const failed = assert.rejects(store.record("a", "archive", { x: 2, y: 2, added: 2, own: 2 }), { code: "ENOSPC" });
    await turn();
    store.change("a", "progress", { y: 3, own: 3 });
    await disk.end(full());
    await failed;
    assert.equal(shown(store.get("a")), '{"x": 1, "y": 3, "z": 1, "own": 3}');
    assert.equal(seen.at(-1), 'undo {"x": 2, "y": 3, "z": 1, "added": 2, "own": 3} {"x": 1, "y": 3, "z": 1, "own": 3}');
    await clock.advance(15_000);
    await disk.end();
    assert.deepEqual(session(disk.text, "a"), { x: 1, y: 3, z: 1, own: 3 });
  });

  test("what somebody else has set to the same value stays", async (t) => {
    const { store, disk } = await handStore(t, { runs: {}, sessions: { a: { activity: "processing", expired: false } } });
    const off = store.on(({ why }) => {
      if (why === "archive") store.change("a", "progress", { heard: true, both: 1 }); // At once, and from within.
    });
    const archived = { archived: true, expired: true, heard: true, both: 1 };
    const failed = assert.rejects(store.record("a", "archive", archived), { code: "ENOSPC" });
    off();
    await turn();
    // The turn ends meanwhile, and that is no part of what could not be saved.
    store.change("a", "end", { activity: "done", expired: true, result: "x" });
    await disk.end(full());
    await failed;
    const left = '{"activity": "done", "expired": true, "heard": true, "both": 1, "result": "x"}';
    assert.equal(shown(store.get("a")), left);
    // The next one begins anew.
    const again = assert.rejects(store.record("a", "archive", { expired: 1, both: 2 }), { code: "ENOSPC" });
    await disk.end(full());
    await again;
    assert.equal(shown(store.get("a")), left);
  });

  test("it is undone before the next write, for a crash after that one would bring it back", async (t) => {
    const { store, disk } = await handStore(t, { runs: {}, sessions: { a: { x: 1 }, b: { x: 1 } } });
    const failed = assert.rejects(store.record("a", "archive", { x: 2 }), { code: "ENOSPC" });
    const begun = assert.rejects(store.record("new", "begin", { x: 2 }), { code: "ENOSPC" });
    await turn();
    store.change("b", "end", { x: 2 });
    const saved = store.saved(); // So the writer goes on at once.
    await disk.end(full());
    await disk.end();
    await Promise.all([failed, begun, saved]);
    assert.deepEqual((JSON.parse(disk.text) as { sessions: object }).sessions, { a: { x: 1 }, b: { x: 2 } });
  });

  test("a turn that could not begin does not run", async (t) => {
    const { store, disk } = await handStore(t, { runs: {}, sessions: { a: { activity: "done" } } });
    const failed = assert.rejects(store.record("a", "begin", { activity: "processing" }), { code: "ENOSPC" });
    assert.equal(store.isRunning("a"), true);
    await disk.end(full());
    await failed;
    assert.deepEqual([store.isRunning("a"), shown(store.get("a"))], [false, '{"activity": "done"}']);
  });

  test("one on another machine never runs here, and is gone again as well", async (t) => {
    const { store, disk } = await handStore(t, { runs: {}, sessions: {} });
    const seen: string[] = [];
    store.on(({ sid, why }) => seen.push(`${why} ${sid}`));
    const kept = store.record("box/a", "elsewhere", { run: "r", at: "one", node: "box" });
    await disk.end();
    await kept;
    assert.deepEqual([store.isRunning("box/a"), store.run("r")], [false, ["box/a"]]);
    // That machine may give a name twice. Then the last task counts, and it is in its own run too.
    const again = store.record("box/a", "elsewhere", { run: "s", at: "two", node: "box" });
    await disk.end();
    await again;
    const failed = assert.rejects(store.record("box/b", "elsewhere", { run: "t", at: "x", node: "box" }), { code: "ENOSPC" });
    await disk.end(full());
    await failed;
    assert.deepEqual([[...store.sids()], store.run("s"), store.run("t")], [["box/a"], ["box/a"], []]);
    assert.equal(shown(store.get("box/a")), '{"run": "s", "at": "two", "node": "box"}');
    assert.deepEqual(seen, ["elsewhere box/a", "elsewhere box/a", "elsewhere box/b", "undo box/b"]);
  });

  test("one that was removed meanwhile does not come back", async (t) => {
    const { store, disk } = await handStore(t, { runs: {}, sessions: { a: { x: 1 } } });
    const failed = assert.rejects(store.record("a", "archive", { x: 2 }), { code: "ENOSPC" });
    await turn();
    store.remove(new Set(["a"]));
    await disk.end(full());
    await failed;
    assert.deepEqual([...store.sids()], []);
  });
});

test("the late end of an earlier turn changes nothing", async (t) => {
  const { store } = await handStore(t, { runs: {}, sessions: { old: { activity: "done" } } });
  assert.deepEqual([store.turnOf("old"), store.isRunning("old")], [0, false]);
  store.change("a", "begin", { activity: "processing" });
  const first = store.turnOf("a");
  assert.deepEqual([first, store.isRunning("a")], [1, true]);
  store.change("a", "progress", { preview: "x" }, first);
  assert.equal(store.isRunning("a"), true);
  store.change("a", "end", { activity: "failed" }, first);
  assert.equal(store.isRunning("a"), false);
  store.change("a", "begin", { activity: "processing" });
  const seen: Change[] = [];
  store.on((change) => seen.push(change));
  const late = store.change("a", "end", { activity: "done" }, first);
  assert.deepEqual([shown(late), store.isRunning("a"), seen], [shown(store.get("a")), true, []]);
  assert.equal(store.get("a")?.get("activity"), "processing");
  store.change("a", "end", { activity: "done" }, store.turnOf("a"));
  assert.deepEqual([store.get("a")?.get("activity"), store.turnOf("a"), store.isRunning("a")], ["done", 2, false]);
  store.remove(new Set(["a"]));
  assert.equal(store.turnOf("a"), 0);
});

test("the time of a turn counts from its begin to its end", async (t) => {
  const { store, disk, clock } = await handStore(t, { runs: {}, sessions: { a: { activity: "done" } } });
  await clock.advance(1000);
  assert.deepEqual([store.spent("a"), store.spent("none")], [null, null]);
  store.change("a", "begin", { activity: "processing" });
  await clock.advance(1500);
  store.change("a", "progress", { preview: "x" });
  assert.equal(store.spent("a"), 1500);
  assert.equal(store.stopClock("a"), 1500); // Its command is over, but not yet the turn.
  await clock.advance(700);
  assert.deepEqual([store.spent("a"), store.isRunning("a")], [1500, true]);
  store.change("a", "end", { activity: "done" });
  assert.deepEqual([store.spent("a"), store.stopClock("a"), store.stopClock("none")], [null, null, null]);
  store.change("a", "begin", { activity: "processing" });
  assert.equal(store.spent("a"), 0);
  await disk.end();
});

test("a session that is about to have a next turn counts as running, and its entry stays as it was", async (t) => {
  const { store, clock, disk } = await handStore(t, { sessions: { a: { activity: "done" } } });
  const seen: string[] = [];
  store.on(({ sid, why, before, after }) => void seen.push(`${sid} ${why} ${before === after}`));
  const entry = store.get("a");
  const callOff = store.prepare("a");
  await clock.advance(1500);
  assert.deepEqual([store.isPreparing("a"), store.isRunning("a"), store.spent("a"), store.turnOf("a")], [true, true, 1500, 0]);
  callOff();
  assert.deepEqual([store.isPreparing("a"), store.isRunning("a"), store.get("a")], [false, false, entry]);
  callOff();
  assert.deepEqual(seen, ["a progress true"]); // Whoever waits for the session has to look again.
  assert.equal(disk.isBusy, false);
  const late = store.prepare("a");
  await clock.advance(1000);
  store.change("a", "begin", { activity: "processing" });
  late(); // Its turn has begun, so there is nothing to call off.
  assert.deepEqual([store.isPreparing("a"), store.isRunning("a"), store.spent("a"), seen.length], [false, true, 0, 2]);
  store.change("a", "end", { activity: "done" });
  assert.equal(store.isRunning("a"), false);
  const old = store.prepare("a");
  old();
  store.prepare("a");
  old(); // It is not about this one.
  assert.equal(store.isPreparing("a"), true);
  store.remove(new Set(["a"]));
  assert.equal(store.isRunning("a"), false);
  await disk.end();
});

describe("listeners", () => {
  test("hear every change in its order, also one that comes from a listener", async (t) => {
    const { store } = await handStore(t);
    const seen: string[] = [];
    const listen = (name: string) => ({ sid, why, before, after }: Change) => {
      seen.push(`${name} ${sid} ${why} ${shown(before)} ${shown(after)}`);
      if (name === "one" && why === "begin") store.change(sid, "progress", { x: 2 });
    };
    store.on(listen("one"));
    const off = store.on(listen("two"));
    store.change("a", "begin", { x: 1 });
    assert.deepEqual(seen, [
      'one a begin undefined {"x": 1}',
      'two a begin undefined {"x": 1}',
      'one a progress {"x": 1} {"x": 2}',
      'two a progress {"x": 1} {"x": 2}',
    ]);
    off();
    store.change("a", "end", { x: 3 });
    assert.deepEqual(seen.slice(4), ['one a end {"x": 2} {"x": 3}']);
  });

  test("one that throws harms neither the change nor the others", async (t) => {
    const { store, disk, said } = await handStore(t);
    const seen: string[] = [];
    store.on(() => {
      throw new Error("broken");
    });
    store.on(({ sid }) => seen.push(sid));
    store.change("a", "begin", { x: 1 });
    store.change("b", "begin", { x: 1 });
    await disk.end();
    assert.deepEqual([seen, Object.keys((JSON.parse(disk.text) as { sessions: object }).sessions)], [["a", "b"], ["a", "b"]]);
    assert.equal(said.length, 2);
    assert.match(said[0] ?? "", /^a listener has failed: Error: broken\n/);
  });
});

describe("a crash", () => {
  /** Numbers that look like chance, and are the same at every run. */
  function chance(seed: number): (most: number) => number {
    let state = seed;
    return (most) => {
      state = (Math.imul(state, 1_103_515_245) + 12_345) >>> 0;
      return Math.floor((state / 2 ** 32) * most);
    };
  }

  test("between any two steps loses nothing that was said to be saved", async (t) => {
    for (const seed of [1, 2, 3, 4, 5, 6, 7, 8]) {
      const next = chance(seed);
      const { registry, clock, say } = installation(t, { runs: {}, sessions: {} });
      let text = fs.readFileSync(registry, "utf8");
      let promised = new Map<string, number>(); // What each session is at least, after a crash now.
      const refused: { sid: string; n: number }[] = []; // And what it is never, for that was undone.
      const check = (): void => {
        for (const [sid, n] of promised) {
          const found = session(text, sid) as { n: number } | undefined;
          assert.ok(found !== undefined && found.n >= n, `seed ${seed}: ${sid} was ${n}`);
        }
        for (const { sid, n } of refused) assert.notEqual((session(text, sid) as { n?: number } | undefined)?.n, n);
        const runs = (JSON.parse(text) as { runs: { r?: { sid: string }[] } }).runs.r ?? [];
        const sids = Object.keys((JSON.parse(text) as { sessions: object }).sessions);
        assert.deepEqual(runs.map(({ sid }) => sid), sids);
      };
      const disk = async (_path: string, whole: string): Promise<void> => {
        for (let steps = next(3); steps >= 0; steps -= 1) {
          await turn();
          check(); // Before the new file has its name, the old one is there.
        }
        if (isBad && next(4) === 0) throw full();
        text = whole;
        check();
        await turn();
      };
      const store = await Store.open(registry, { clock, say, disk });
      const queue = new Queue();
      let isBad = true;
      let count = 0;
      const work = async (): Promise<void> => {
        for (let left = next(4); left > 0; left -= 1) await turn();
        const sid = `cli-${next(6)}`;
        const saved = (n: number) => (promised = new Map([...promised, [sid, Math.max(n, promised.get(sid) ?? 0)]]));
        const fields = (): { n: number; run: string; at: string } => ({ n: (count += 1), run: "r", at: "now" });
        if (store.get(sid) !== undefined && next(2) === 0) {
          await queue.run(sid, async () => {
            const { n, ...rest } = fields();
            await store.record(sid, "archive", { n, ...rest }).then(() => saved(n), () => refused.push({ sid, n }));
          });
        } else {
          const { n, ...rest } = fields();
          store.change(sid, store.get(sid) === undefined ? "begin" : "end", { n, ...rest });
          await store.saved().then(() => saved(n), () => undefined); // Nothing was promised.
        }
        check();
      };
      for (let round = 0; round < 30; round += 1) await Promise.all(Array.from({ length: 5 }, work));
      isBad = false;
      await store.saved();
      check();
      for (const [sid, entry] of store.entries()) assert.deepEqual(session(text, sid), Object.fromEntries(entry));
      assert.ok(refused.length > 3 && promised.size > 3, `seed ${seed} tries too little`);
    }
  });
});

test("a thousand sessions", async (t) => {
  const texts = { result: "x".repeat(80), preview: "派活".repeat(40) };
  const one = { target: "cli:x", at: "2026-12-24T01:02:03Z", activity: "done", ...texts };
  const sessions = Object.fromEntries(Array.from({ length: 1000 }, (_, n) => [`cli-${n}`, one]));
  const { registry } = installation(t, { runs: {}, sessions });
  let writes = 0;
  let text = "";
  const disk = async (_path: string, whole: string): Promise<void> => {
    writes += 1;
    await turn();
    text = whole;
  };
  const store = await Store.open(registry, { clock: new HandClock(), disk });
  await store.saved();
  const began = performance.now();
  for (let round = 0; round < 20; round += 1) {
    await Promise.all(
      Array.from({ length: 1000 }, async (_, n) => {
        store.change(`cli-${n}`, "end", { round });
        await store.saved();
        assert.equal((store.get(`cli-${n}`)?.get("round") as number) >= round, true);
      }),
    );
  }
  assert.ok(performance.now() - began < 20_000);
  assert.equal(writes, 21, "20,000 changes in 20 rounds");
  assert.equal(text, `${writeJson(parseJson(text), 2)}\n`);
  assert.equal(Object.keys((JSON.parse(text) as { sessions: object }).sessions).join(), Object.keys(sessions).join());
});
