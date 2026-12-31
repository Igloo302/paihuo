/** paihuo.py and the new version side by side, with sessions of their own, of other machines and of Vibe Island in the same questions. See side-cli.test.ts. */

import assert from "node:assert/strict";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { until } from "./help.ts";
import { ISLAND, isl, islandRow } from "./island-help.ts";
import { Box } from "./node-help.ts";
import { Pair } from "./side-cli-help.ts";

const CLOSED = "/sbin/launchd\\n/bin/zsh\\n";
const LISTS = ["/targets", "/sessions", "/pending", "/health"];

/** Each version is a node of the other one, and both have a Vibe Island. A third machine is a stand-in that the test can switch off. */
async function begun(t: TestContext) {
  const pair = new Pair(t, {});
  const box = await Box.listening(t);
  box.script("/start", { sid: "cli-1" });
  pair.keep("box.token", box.key);
  pair.island(ISLAND, CLOSED);
  pair.put("targets", { v: 1, targets: [{ id: "claude", label: "Claude" }] });
  await pair.begin();
  pair.asNodes([{ name: "box", url: box.url, token_file: "box.token" }]);
  /** What all sessions of both Vibe Islands do. */
  const state = (activity: string, more: object = {}): void => pair.put("sessions", [1, 2, 3, 4, 5, 6].map((n) => islandRow(isl(n), activity, more)));
  const shows = (n: number, text: string): void => pair.put(`show-${isl(n)}`, { sid: isl(n), items: [{ text }] });
  const lists = async (): Promise<void> => {
    for (const path of LISTS) await pair.ask("GET", path);
  };
  /** Until both have asked Vibe Island once more what its sessions do. */
  const look = async (): Promise<void> => {
    const before = pair.looks();
    await until("a look at Vibe Island", () => pair.looks().every((count, n) => count > (before[n] ?? 0)));
  };
  return { pair, box, state, shows, lists, look };
}

test("a run and a wait with sessions of all three, while one after the other fails", async (t) => {
  const { pair, box, state, shows, lists, look } = await begun(t);
  state("processing", { attention: "permission" });
  shows(1, "RESULT: painted");
  shows(2, "RESULT: FAIL no paint");
  box.change("cli-1", { activity: "processing", attention: "question" });
  // The second one is in the Vibe Island of the other version.
  const targets = { near: "claude", far: "other/claude", mine: "cli:echo", theirs: "other/cli:echo", away: "box/cli:stub" };
  for (const [name, target] of Object.entries(targets)) await pair.start(name, target, "x", { run: "r" });
  await pair.over("mine");
  await pair.ask("GET", "/wait?sid=$theirs&timeout=20");
  await lists();
  const sids = Object.keys(targets).map((name) => `$${name}`).join(",");
  const asks = (seconds: number): Promise<number[]> => {
    return Promise.all(["run=r", "run=r&summary=1", `sids=${sids}`].map((what) => pair.ask("GET", `/wait?timeout=${seconds}&${what}`)));
  };
  assert.deepEqual(await asks(1), [200, 200, 200]);

  // The third machine goes away in the middle.
  const without = asks(5);
  await look();
  box.close();
  assert.deepEqual(await without, [200, 200, 200]);
  await lists();
  await box.listen();

  // Vibe Island fails in the middle, here and on the node. Only a run without conclusions is over then.
  const trouble = asks(7);
  await look();
  pair.put("does", "echo no app >&2; exit 1");
  assert.deepEqual(await trouble, [502, 200, 200]);
  await lists();
  pair.put("does", ISLAND);

  const all = asks(12);
  await look();
  box.change("cli-1", { activity: "waiting_for_input", result: "enough" });
  state("done", { duration_sec: 3 });
  assert.deepEqual(await all, [200, 200, 200]);
  for (const name of Object.keys(targets)) for (const path of ["wait?timeout=1&", "show?", "show?extract=result&"]) await pair.ask("GET", `/${path}sid=$${name}`);

  // It is not installed any more. Whoever has sessions there says so in their rows.
  pair.sink();
  assert.deepEqual(await asks(1), [502, 200, 200]);
  await lists();
  pair.asked();
  await pair.end(); // Which session is the first one in registry.json depends on the moment: each version has begun one on the other.
});

test("a batch with tasks for all three, one of them without a conclusion at first", async (t) => {
  const { pair, box, state, shows, lists } = await begun(t);
  state("done");
  shows(1, "RESULT: one");
  shows(3, "RESULT: three");
  // Not the other version: which of the two would come first there depends on the moment.
  const tasks = ["claude", "self/claude", "cli:echo", "box/cli:stub", "self/cli:fail", "claude", "none", "self/none", "self/self/claude"].map((target) => ({ target }));
  box.change("cli-1", { result: "stub" });
  assert.equal(await pair.ask("POST", "/start", { run: "b", text: "x", tasks, max_concurrent: 1, wait: true, timeout: 19 }, "b"), 200);
  for (const more of ["&summary=0&timeout=1", "&timeout=1"]) await pair.ask("GET", `/wait?run=b${more}`);
  shows(2, "RESULT: at last");
  assert.equal(await pair.ask("GET", "/wait?run=b&timeout=9"), 200);
  await lists();

  // Time limits, while nobody says that anything is over.
  state("processing", { attention: "permission" });
  box.change("cli-1", { activity: "processing", attention: "question" });
  const slow = ["claude", "box/cli:stub", "self/claude"].map((target) => ({ target, timeout: 1 }));
  assert.equal(await pair.ask("POST", "/start", { run: "slow", text: "x", tasks: slow, max_concurrent: 1, wait: true, timeout: 19 }, "slow"), 200);
  pair.asked();
  await pair.compareFiles();
  await pair.end();
});
