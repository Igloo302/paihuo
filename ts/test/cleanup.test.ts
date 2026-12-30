import assert from "node:assert/strict";
import * as fs from "node:fs";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { archive } from "../src/core/archive.ts";
import { CleanUp } from "../src/core/cleanup.ts";
import { Handoffs } from "../src/core/handoffs.ts";
import { Logs } from "../src/core/logs.ts";
import { Store } from "../src/core/store.ts";
import { replaceFile } from "../src/os/files.ts";
import { Queue } from "../src/os/queue.ts";
import { idleCli, nobody } from "./cli-help.ts";
import { NOW_MS, coreVectors, installation } from "./core-help.ts";
import { until } from "./help.ts";

const root = process.getuid?.() === 0;
const KEEP = 3;
const full = (): Error => Object.assign(new Error("ENOSPC"), { code: "ENOSPC", errno: -28 });

function old(sid: string, fields: object = {}): [string, object] {
  const at = new Date(NOW_MS - 10 * 86_400_000).toISOString().replace(/\.\d+/, "");
  return [sid, { target: `${sid.slice(0, 3)}:x`, kind: sid.slice(0, 3), at, expired: true, settled: true, ...fields }];
}

/** An installation with these old sessions, each with a log of its age, and its clean-up. */
async function withOld(
  t: TestContext,
  entries: [string, object][],
  disk: (path: string, text: string) => Promise<void> = replaceFile,
  logsOf = (place: string) => new Logs(place),
) {
  const names = entries.map(([sid]) => `${sid}.md`);
  const logs = Object.fromEntries(names.map((name) => [name, "old\n"]));
  const ages = Object.fromEntries(names.map((name) => [name, 10]));
  const place = installation(t, { sessions: Object.fromEntries(entries) }, logs, ages);
  const store = await Store.open(place.registry, { clock: place.clock, say: place.say, disk });
  await store.saved();
  const queue = new Queue();
  const handoffs = new Handoffs(place.folder);
  const parts = { store, logs: logsOf(place.folder), handoffs, queue, clock: place.clock, say: place.say };
  return { ...place, store, queue, parts, cleanUp: new CleanUp({ ...parts, keepDays: KEEP }) };
}

/** Lets some steps of a program happen, and none after them. */
class Crash {
  #left = Infinity;
  #busy = 0;

  after(steps: number): void {
    this.#left = steps;
  }

  async step<T>(work: () => Promise<T>): Promise<T> {
    this.#left -= 1;
    if (this.#left < 0) return new Promise<never>(() => undefined);
    this.#busy += 1;
    try {
      return await work();
    } finally {
      this.#busy -= 1;
    }
  }

  /** Waits until the work is over, or a step was refused and those before it are over. */
  async during(work: Promise<void>): Promise<void> {
    let isOver = false;
    void work.then(() => (isOver = true));
    await until("a crash", () => isOver || (this.#left < 0 && this.#busy === 0));
  }
}

describe("sessions without activity for some days", () => {
  test("go as in Python, with their logs and files", async (t) => {
    const { registry, files, left, after, said: expected, keep_days: keepDays } = coreVectors.ages;
    const texts = Object.fromEntries(Object.keys(files).map((name) => [name, "old\n"]));
    const place = installation(t, registry, texts, files);
    const store = await Store.open(place.registry, { clock: place.clock, say: place.say });
    const parts = { store, logs: new Logs(place.folder), queue: new Queue(), clock: place.clock, say: place.say };
    await new CleanUp({ ...parts, handoffs: new Handoffs(place.folder), keepDays }).pass();
    assert.equal(place.readRegistry(), after);
    assert.deepEqual(Object.keys(files).filter((name) => fs.existsSync(place.log(name))), left);
    assert.deepEqual([fs.readdirSync(place.log("files")), fs.readdirSync(place.log("images"))], [[], []]);
    assert.equal(place.said.join("\n"), expected);
  });

  test("nothing is written if none goes", async (t) => {
    const at = new Date(NOW_MS).toISOString().replace(/\.\d+/, "");
    const { cleanUp, registry } = await withOld(t, [old("cli-new", { at })]);
    const before = fs.statSync(registry);
    await cleanUp.pass();
    const after = fs.statSync(registry);
    assert.deepEqual([after.ino, after.mtimeMs], [before.ino, before.mtimeMs]);
  });

  test("many of them need few writes and few open files", async (t) => {
    let writes = 0;
    const disk = async (path: string, text: string): Promise<void> => {
      writes += 1;
      await new Promise((resolve) => setTimeout(resolve, 10)); // Some disks are so fast that nothing has to wait.
      await replaceFile(path, text);
    };
    const { cleanUp, store, log } = await withOld(t, Array.from({ length: 1000 }, (_, n) => old(`cli-${n}`)), disk);
    writes = 0;
    await cleanUp.pass();
    assert.deepEqual([store.sids(), fs.readdirSync(log(""))], [[], []]);
    // Each has all sessions in it, so with a write for every few of them many would take minutes.
    assert.ok(writes <= 20, String(writes));
  });

  test("one that runs stays, whatever its entry says", async (t) => {
    const { cleanUp, store } = await withOld(t, [old("a2a-runs"), old("cli-goes")]);
    store.change("a2a-runs", "begin", { activity: "processing" });
    await cleanUp.pass();
    assert.deepEqual(store.sids(), ["a2a-runs"]);
    store.change("a2a-runs", "end", { activity: "done" });
    await cleanUp.pass();
    assert.deepEqual(store.sids(), []);
  });

  test("one that is archived meanwhile leaves no log behind", async (t) => {
    const asks = { kind: "a2a", expired: false, attention: "input-required", remote: { task: "t", open: true } };
    const entries = Array.from({ length: 100 }, (_, n) => old(`a2a-${n}`, asks));
    const place = await withOld(t, entries);
    const { cleanUp, store, log, parts } = place;
    const cli = idleCli(place, store, parts.queue);
    const pass = cleanUp.pass();
    const archives = entries.map(async ([sid], n) => {
      await new Promise((resolve) => setTimeout(resolve, n / 2)); // Before it, during it and after it.
      return archive({ ...parts, acp: nobody, a2a: nobody, cli }, sid);
    });
    const answers = await Promise.all(archives);
    await pass;
    const logs = fs.readdirSync(log("")).map((name) => name.replace(".md", "")).sort();
    assert.deepEqual(logs, store.sids().sort());
    // Whoever is told that it is archived finds it so.
    const told = entries.map(([sid]) => sid).filter((_, n) => answers[n]?.status === 200);
    assert.deepEqual(told.sort(), logs);
    assert.ok(answers.every(({ status }) => status === 200 || status === 404));
    assert.ok(logs.length < 100, "nothing was removed");
  });

  test("a message that came just before counts", async (t) => {
    const { cleanUp, store, queue, log } = await withOld(t, [old("cli-asked"), old("cli-goes")]);
    const { promise, resolve } = Promise.withResolvers<void>();
    // Somebody sends a message, and the clean-up has to wait for that.
    const sending = queue.run("cli-asked", async () => {
      await promise;
      store.change("cli-asked", "begin", { activity: "processing", expired: false });
    });
    const pass = cleanUp.pass();
    setTimeout(resolve, 30);
    await Promise.all([sending, pass]);
    assert.deepEqual([store.sids(), fs.existsSync(log("cli-asked.md"))], [["cli-asked"], true]);
  });
});

test("a session that changes just when it would go stays", async (t) => {
  let meanwhile = (): void => undefined;
  class SlowLogs extends Logs {
    override async lastWritten(sid: string): Promise<number | null> {
      const at = await super.lastWritten(sid);
      meanwhile(); // Such as a /stop, which waits for nobody.
      return at;
    }
  }
  const { cleanUp, store, log } = await withOld(t, [old("cli-1")], replaceFile, (place) => new SlowLogs(place));
  meanwhile = () => void store.change("cli-1", "stop", { activity: "failed" });
  await cleanUp.pass();
  assert.deepEqual([store.sids(), fs.existsSync(log("cli-1.md"))], [["cli-1"], true]);
  meanwhile = () => undefined;
  await cleanUp.pass();
  assert.deepEqual(store.sids(), []);
});

describe("trouble during a pass", () => {
  test("a log that cannot be deleted keeps its entry and stops nothing else", { skip: root }, async (t) => {
    const { cleanUp, store, log, said } = await withOld(t, [old("acp-stuck"), old("cli-goes")]);
    fs.rmSync(log("acp-stuck.md"));
    fs.mkdirSync(log("acp-stuck.md"));
    const then = NOW_MS / 1000 - 10 * 86_400;
    fs.utimesSync(log("acp-stuck.md"), then, then);
    await cleanUp.pass();
    assert.deepEqual(store.sids(), ["acp-stuck"]);
    const words = process.platform === "darwin" ? "[Errno 1] Operation not permitted" : "[Errno 21] Is a directory";
    assert.deepEqual(said.splice(0), [`cannot remove old log: ${words}: '${log("acp-stuck.md")}'`]);
    fs.rmdirSync(log("acp-stuck.md"));
    await cleanUp.pass();
    assert.deepEqual([store.sids(), said], [[], []]);
  });

  test("a folder that is a link stays, and what is behind it", async (t) => {
    const { cleanUp, store, folder, log } = await withOld(t, [old("acp-linked")]);
    fs.mkdirSync(`${folder}/elsewhere`);
    fs.writeFileSync(`${folder}/elsewhere/keep`, "");
    fs.mkdirSync(log("files"));
    fs.symlinkSync(`${folder}/elsewhere`, log("files/acp-linked"));
    await cleanUp.pass();
    const left = [`${folder}/elsewhere`, log("files")].map((path) => fs.readdirSync(path));
    assert.deepEqual([store.sids(), left], [[], [["keep"], ["acp-linked"]]]);
  });

  test("on a full disk a session that can go on keeps its log", async (t) => {
    let isFull = false;
    const disk = (path: string, text: string): Promise<void> => (isFull ? Promise.reject(full()) : replaceFile(path, text));
    const { cleanUp, store, log, said, clock } = await withOld(t, [old("cli-goes-on"), old("acp-ended")], disk);
    isFull = true;
    await cleanUp.pass();
    // The one that takes messages has to be marked first. The other one has no log any more.
    assert.deepEqual([store.sids(), fs.readdirSync(log(""))], [["cli-goes-on"], ["cli-goes-on.md"]]);
    assert.equal(store.get("cli-goes-on")?.has("removed"), false);
    assert.ok(said.some((line) => line.startsWith("cannot expire old sessions: [Errno 28] No space left on device")));
    assert.ok(said.some((line) => line.startsWith("cannot forget old sessions: [Errno 28] No space left on device")));
    isFull = false;
    await clock.advance(15_000);
    await cleanUp.pass();
    await store.saved();
    assert.deepEqual([store.sids(), fs.readdirSync(log(""))], [[], []]);
  });

  test("a crash between any two steps leaves no log without its entry, and the next start ends it", async (t) => {
    // Each write and each removal is a step. When there are none left, nothing happens any more.
    const entries = [old("cli-1"), old("acp-2", { session: "s" }), old("acp-3"), old("cli-4", { expired: false })];
    for (let last = 0; last < 7; last += 1) {
      const crash = new Crash();
      const disk = (path: string, text: string): Promise<void> => crash.step(() => replaceFile(path, text));
      class SteppingLogs extends Logs {
        override remove(sid: string, turns: number): Promise<string[]> {
          return crash.step(() => super.remove(sid, turns));
        }
      }
      const { cleanUp, registry, folder, clock, say, log } = await withOld(t, entries, disk, (place) => new SteppingLogs(place));
      crash.after(last);
      await crash.during(cleanUp.pass());
      const store = await Store.open(registry, { clock, say });
      for (const name of fs.readdirSync(log(""))) assert.ok(store.get(name.replace(".md", "")), `step ${last}: ${name}`);
      for (const [sid, entry] of store.entries()) {
        const canGoOn = entry.has("session") || sid.startsWith("cli");
        if (canGoOn && !fs.existsSync(log(`${sid}.md`))) assert.equal(entry.get("removed"), true, `step ${last}: ${sid}`);
      }
      const parts = { store, logs: new Logs(folder), handoffs: new Handoffs(folder), queue: new Queue(), clock, say };
      await new CleanUp({ ...parts, keepDays: KEEP }).pass();
      assert.deepEqual([store.sids(), fs.readdirSync(log(""))], [["cli-4"], ["cli-4.md"]], `step ${last}`);
    }
  });
});

describe("the time of a pass", () => {
  test("is the start, and then every hour until the end", async (t) => {
    const { cleanUp, store, clock } = await withOld(t, [old("cli-1")]);
    await cleanUp.begin();
    assert.deepEqual(store.sids(), []);
    const again = (sid: string): void => void store.change(sid, "begin", Object.fromEntries(Object.entries(old(sid)[1])));
    again("cli-2");
    store.change("cli-2", "end", {});
    await clock.advance(3_599_000);
    assert.deepEqual(store.sids(), ["cli-2"]);
    await clock.advance(1000);
    await until("the second pass", () => store.sids().length === 0);
    again("cli-3");
    store.change("cli-3", "end", {});
    cleanUp.end();
    await clock.advance(10 * 3_600_000);
    assert.deepEqual(store.sids(), ["cli-3"]);
  });

  test("the end does not wait for all of a long one, and none comes after it", async (t) => {
    let first = (): void => undefined;
    class EndingLogs extends Logs {
      override remove(sid: string, turns: number): Promise<string[]> {
        first();
        return super.remove(sid, turns);
      }
    }
    const entries = Array.from({ length: 200 }, (_, n) => old(`cli-${n}`));
    const { cleanUp, store, clock, log } = await withOld(t, entries, replaceFile, (place) => new EndingLogs(place));
    first = () => cleanUp.end();
    await cleanUp.begin();
    const left = store.sids().length;
    assert.ok(left >= 100 && left < 200, String(left));
    assert.equal(fs.readdirSync(log("")).length, left); // What has lost its log is forgotten.
    await clock.advance(10 * 3_600_000);
    assert.equal(store.sids().length, left);
  });

  test("never comes if nobody has asked for it", async (t) => {
    const { parts, store, clock } = await withOld(t, [old("cli-1")]);
    const cleanUp = new CleanUp({ ...parts, keepDays: 0 });
    await cleanUp.begin();
    await clock.advance(30 * 3_600_000);
    assert.deepEqual(store.sids(), ["cli-1"]);
  });
});
