/** Vibe Island: what its command is asked, and what becomes of its answers. Whole servers with it are in side-island.test.ts. */

import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { describe, test } from "node:test";

import { fetchConclusion } from "../src/core/elsewhere.ts";
import { HINT } from "../src/core/island.ts";
import { IslandHealth } from "../src/core/island-health.ts";
import { isAppClosed, sidIn } from "../src/core/island-words.ts";
import { HandClock } from "../src/os/clock.ts";
import type { JsonValue } from "../src/os/json.ts";
import { passing } from "./acp-help.ts";
import { like, until, usedMemory } from "./help.ts";
import { FAILS, HandCommand, LATE, SID, islandVectors, me, says, sayingAs, withIsland } from "./island-help.ts";
import { enable, writePlugin } from "./plugin-help.ts";
import { request, routesOf, textOf } from "./route-help.ts";
import { full } from "./store-help.ts";

const CLOSED = "/sbin/launchd\n";
const RUNNING = { closed: CLOSED, unknown: "", open: "/Applications/Vibe Island.app/Contents/MacOS/Vibe Island\n" };

test("the answers are those of paihuo.py", async (t) => {
  const one = (): ReturnType<typeof withIsland> => withIsland(t, undefined, {}, islandVectors.registry);
  let paihuo = await one();
  for (const { ask, asked, answers } of islandVectors.cases) {
    const [, method = "", path = "", body = ""] = /^(\w+) (\S+) ?(.*)$/s.exec(ask) ?? [];
    const seen: unknown[] = [];
    for (const { said, app, status, body: expected, after } of answers) {
      const vector = islandVectors.said[said] ?? assert.fail();
      const { core, clock, command, readRegistry } = paihuo;
      command.asked.length = 0;
      command.script = () => sayingAs(vector);
      command.programs = RUNNING[app];
      const answer = routesOf(core)(request(method, path, { body }));
      const reply = await (path.startsWith("/wait") ? passing(clock, answer, 200) : answer);
      const what = `${ask} ${app} ${JSON.stringify(vector).slice(0, 200)}`;
      assert.deepEqual([reply.status, like(expected, await textOf(reply))], [status, expected], what);
      if (method === "POST") assert.deepEqual(JSON.parse(readRegistry()), JSON.parse(after ?? islandVectors.registry), what);
      seen.push(...command.asked);
      if (after !== undefined) paihuo = await one();
      if (path === "/health") await clock.advance(60_000); // So long it remembers this.
    }
    assert.deepEqual(new Set(seen.map((words) => JSON.stringify(words))), new Set(asked.map((words) => JSON.stringify(words))), ask);
    if (path === "/health") paihuo = await one(); // For the right time.
  }
  assert.equal(paihuo.readRegistry(), (await one()).readRegistry()); // No question has changed anything.
});

test("which programs are the app of Vibe Island", () => {
  for (const { programs, fields } of islandVectors.programs) assert.equal(isAppClosed(programs), fields.island !== undefined, programs);
  assert.equal(islandVectors.programs.find(({ fields }) => fields.hint)?.fields.hint, HINT);
});

describe("a task that it has taken", () => {
  test("is one of ours, and keeps what others have written into its entry", async (t) => {
    const registry = { runs: { a: [{ sid: SID, at: "x" }] }, sessions: { [SID]: { target: "codex", run: "a", at: "x", later: [1] }, "cli-1": { kind: "cli", target: "cli:x" } } };
    const { start, entries, runs, command } = await withIsland(t, () => says({ sid: SID }), {}, registry);
    assert.equal((await start({ run: "b" })).body["run"], "b");
    const at = "2026-12-24T12:04:05Z";
    assert.deepEqual(entries()[SID], { target: "claude", run: "b", at, later: [1] });
    assert.deepEqual(runs(), { a: [{ sid: SID, at: "x" }], b: [{ sid: SID, at }] });
    // No session of another kind loses its past because Vibe Island uses its name.
    command.script = () => says({ sid: "cli-1" });
    assert.deepEqual((await start()).body["sid"], "cli-1");
    assert.deepEqual(entries()["cli-1"]?.["target"], "cli:x");
  });

  test("is told although the disk is full, but not as one of ours", async (t) => {
    let fault: Error | null = null;
    const disk = async (path: string, text: string): Promise<void> => {
      if (fault !== null) throw fault;
      writeFileSync(path, text);
    };
    const { start, core, entries } = await withIsland(t, (words) => says(words[0] === "start" ? { sid: SID } : { sessions: [{ sid: SID }] }), { disk });
    fault = full();
    const stdout = JSON.stringify({ sid: SID });
    assert.deepEqual(await start({ run: "r" }), { status: 200, body: { exit_code: 0, stdout, stderr: "", registry_error: "[Errno 28] No space left on device" } });
    fault = new Error("a mistake of ours");
    await assert.rejects(start(), fault);
    fault = null;
    assert.match(String((await core.sessions(me)).body["stdout"]), /"mine": false/);
    assert.equal((await core.wait(me, { run: "r", timeout: 1, summary: null })).status, 404);
    assert.deepEqual(entries(), {});
  });

  test("has the same sid in memory as in registry.json, which takes no half of a character", () => {
    assert.equal(sidIn('{"sid": " isl-\\ud83d-1 "}'), "isl-\ufffd-1");
  });

  test("is one of ours also if another one with the same sid could not be written down", async (t) => {
    let [writes, next] = [0, Promise.resolve()];
    const disk = async (path: string, text: string): Promise<void> => {
      writes += 1;
      const mine = next;
      next = Promise.resolve();
      await mine;
      writeFileSync(path, text);
    };
    const { start, entries } = await withIsland(t, () => says({ sid: SID }), { disk });
    const { promise, reject } = Promise.withResolvers<void>();
    [writes, next] = [0, promise];
    const both = Promise.all([start({ run: "a" }), start({ run: "b" })]);
    await until("the first one is about to be written down", () => writes > 0);
    reject(full());
    assert.deepEqual((await both).map(({ body }) => [body["run"], body["registry_error"]]), [[undefined, "[Errno 28] No space left on device"], ["b", undefined]]);
    assert.equal(entries()[SID]?.["run"], "b");
  });

  test("is not given to it twice, whatever has become of the first try", async (t) => {
    const { start, command } = await withIsland(t, () => LATE);
    assert.equal((await start()).status, 504);
    assert.equal(command.asked.length, 1);
  });

  test("a message may be for the turn that runs", async (t) => {
    const { core, command } = await withIsland(t, () => says("fine"));
    const sent = async (...more: (readonly [string, JsonValue])[]): Promise<readonly string[] | undefined> => {
      await core.send(me, { sid: ` ${SID} `, text: " x ", more: new Map(more) });
      return command.asked.at(-1)?.[0];
    };
    for (const yes of [true, 1, " Yes "]) assert.deepEqual(await sent(["model", "m"], ["steer", yes]), ["send", SID, " x ", "--steer"]);
    for (const no of [false, 0, "on", null]) assert.deepEqual(await sent(["steer", no]), ["send", SID, " x "]);
    assert.deepEqual(await sent(), ["send", SID, " x "]);
  });
});

test("the list of targets fails as a whole if the app is open and does not answer", async (t) => {
  const { core, command, folder } = await withIsland(t);
  writePlugin(folder, "echo");
  enable(folder, "echo");
  assert.deepEqual((await core.targets(me)).body["plugins"], new Map([["echo", "ok"]]));
  command.script = () => LATE;
  assert.deepEqual(await core.targets(me), { status: 504, body: { exit_code: 124, stdout: "", stderr: LATE.stderr, error: "timeout" } });
});

test("what is kept of a long answer does not keep all of it in memory", async () => {
  const [before, kept] = [usedMemory(), [] as unknown[]];
  for (let n = 0; n < 20; n += 1) {
    const [long, sid] = ["x".repeat(4_000_000), `isl-with-a-long-number-${n}`];
    kept.push(sidIn(`{"sid": "${sid}", ${long}`), sidIn(JSON.stringify({ sid, long })));
    const body = { exit_code: 0, result: `the-task-with-the-number-${n + 10}-is-done${long}`.slice(0, 35) };
    kept.push(await fetchConclusion({ ask: async () => ({ status: 200, body }), isLater: () => false, clock: new HandClock(), until: 0, ends: [] }));
  }
  const left = usedMemory() - before;
  assert.ok(left < 20_000_000, String(left)); // Of 240 MB.
  assert.deepEqual(kept.slice(-3), ["isl-with-a-long-number-19", "isl-with-a-long-number-19", { result: "the-task-with-the-number-29-is-done" }]);
});

test("whoever is cut off by the end of paihuo is told so", async (t) => {
  const { core, start } = await withIsland(t, async () => null);
  const page = { sid: SID, limit: null, offset: 0 };
  const answers = await Promise.all([
    ...[core.targets(me), core.sessions(me), core.pending(me), start(), core.send(me, { sid: SID, text: "x" }), core.stop(me, SID), core.archive(me, SID), core.resume(me, "resume", SID)],
    ...[core.island(me, { what: "usage" }), core.show(me, { ...page, extract: "" }), core.show(me, { ...page, extract: "result" })],
    ...[core.wait(me, { sid: SID, timeout: 1 }), core.wait(me, { sids: [SID], timeout: 1, summary: true })],
  ]);
  for (const answer of answers) assert.deepEqual(answer, { status: 503, body: { error: "paihuo is stopping" } });
});

describe("/health", () => {
  const LISTED = says({ targets: [{ id: "a" }, { id: "b" }] });
  /** Its state and count, and how often somebody has asked the command and looked for the app since the last time. */
  function health(command: HandCommand, clock: HandClock) {
    const island = new IslandHealth(command, clock);
    return async (seconds = 0) => {
      await clock.advance(seconds * 1000);
      const [asked, looks] = [command.asked.length, command.looks];
      const { state, count } = await island.state();
      return [state, count, command.asked.length - asked, command.looks - looks];
    };
  }

  test("one answer is kept for half a minute, a bad one as well", async () => {
    for (const [said, state, count, looks] of [[LISTED, "ok", 2, 0], [FAILS, "error", null, 1], [says("{}"), "error", null, 1], [LATE, "error", null, 1]] as const) {
      const [clock, command] = [new HandClock(), new HandCommand(() => said)];
      const look = health(command, clock);
      await clock.advance(100_000);
      assert.deepEqual(await look(), [state, count, 1, looks]);
      assert.deepEqual([await look(1), await look(28.9)], [[state, count, 0, 0], [state, count, 0, 0]]);
      assert.deepEqual(await look(0.2), [state, count, 1, looks]);
      command.hasGone = true;
      assert.deepEqual(await look(), ["missing", null, 0, 0]);
    }
  });

  test("an app that was opened is soon seen, although its command may need a moment", async () => {
    for (const closedFor of [5, 40]) {
      const [clock, command] = [new HandClock(), new HandCommand()];
      command.programs = CLOSED;
      const look = health(command, clock);
      assert.deepEqual(await look(), ["not_running", null, 1, 1]);
      assert.deepEqual(await look(1), ["not_running", null, 0, 1]);
      assert.deepEqual(await look(1), ["not_running", null, 0, 0]);
      assert.deepEqual((await look(closedFor)).slice(0, 2), ["not_running", null]);
      command.programs = RUNNING.open;
      assert.deepEqual((await look(2)).slice(0, 3), ["error", null, 1]);
      assert.deepEqual(await look(1), ["error", null, 0, 0]);
      assert.deepEqual((await look(1)).slice(0, 3), ["error", null, 1]);
      command.script = () => LISTED;
      assert.deepEqual((await look(2)).slice(0, 3), ["ok", 2, 1]);
      assert.deepEqual(await look(29), ["ok", 2, 0, 0]);
    }
  });

  test("many who ask share one command, and get its last answer as long as that is not old", async () => {
    const [clock, command] = [new HandClock(), new HandCommand(() => LISTED)];
    const island = new IslandHealth(command, clock);
    const wait = (): ((count: number) => void) => {
      const { promise, resolve } = Promise.withResolvers<void>();
      let count = 0;
      command.script = (words, limits) => {
        assert.deepEqual([words, limits], [["start", "--list"], { seconds: 5, leavesNothing: true }]);
        return promise.then(() => says({ targets: Array.from({ length: count }, () => ({})) }));
      };
      return (found) => {
        count = found;
        resolve();
      };
    };
    const counts = async (answers: readonly Promise<{ readonly count: number | null }>[]) => (await Promise.all(answers)).map(({ count }) => count);
    const ask = (): Promise<{ readonly count: number | null }>[] => Array.from({ length: 8 }, () => island.state());
    const [end, first] = [wait(), ask()];
    await clock.advance(10);
    end(3);
    assert.deepEqual([await counts(first), command.asked.length], [Array(8).fill(3), 1]);
    await clock.advance(31_000);
    const [endAgain, renewing] = [wait(), island.state()];
    assert.deepEqual(await counts(ask()), Array(8).fill(3));
    await clock.advance(10);
    assert.deepEqual([await counts(ask()), command.asked.length], [Array(8).fill(3), 2]);
    await clock.advance(30_000); // Now it is too old for everybody.
    const late = ask();
    await clock.advance(10);
    endAgain(4);
    assert.deepEqual([(await renewing).count, await counts(late), command.asked.length], [4, Array(8).fill(4), 2]);
  });
});
