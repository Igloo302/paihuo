import assert from "node:assert/strict";
import { test } from "node:test";

import { STOP_MS, Turns } from "../src/core/turns.ts";
import type { Turn } from "../src/core/turns.ts";
import { HandClock } from "../src/os/clock.ts";
import type { Agent, HowEnded } from "../src/os/process.ts";
import { cliVectors } from "./cli-help.ts";
import { turn as moment } from "./store-help.ts";

async function taken(turns: Turns, sid: string): Promise<Turn> {
  const { turn, refusal } = await turns.take(sid);
  assert.ok(turn !== null, JSON.stringify(refusal));
  return turn;
}

/** An agent that ends when the test says so. */
function slowAgent() {
  const { promise, resolve } = Promise.withResolvers<HowEnded>();
  let asked = 0;
  const end = (): Promise<HowEnded> => {
    asked += 1;
    return promise;
  };
  return { agent: { end } as unknown as Agent, ended: () => resolve("asked"), asked: () => asked };
}

/** Whether a promise is still open. */
async function isOpen(promise: Promise<unknown>): Promise<boolean> {
  const open = Symbol("open");
  await moment();
  return (await Promise.race([promise, Promise.resolve(open)])) === open;
}

// Who gets a place, and who has to wait for one, is in places.test.ts.
test("each turn has a place of its own, and a session only one turn", async () => {
  const turns = new Turns("cli", 2, new HandClock());
  const both = [turns.take("a"), turns.take("b")];
  const [one] = [turns.get("a")]; // Whoever wants to stop it finds it at once.
  assert.deepEqual((await Promise.all(both)).map(({ turn }) => turn?.sid), ["a", "b"]);
  assert.ok(one !== undefined);
  assert.deepEqual((await turns.take("a")).refusal, { status: 409, body: { error: "cli turn in progress" } });
  assert.deepEqual((await turns.take("c")).refusal, { status: 429, body: { error: "cli concurrency limit" } });
  const next = turns.take("c", { ms: 1000, joined: () => undefined });
  turns.free(one);
  assert.deepEqual([turns.get("a"), turns.get("c")?.sid, (await next).refusal], [undefined, "c", null]);
});

test("a stop waits for the agent, and then for the end to be recorded", async () => {
  const clock = new HandClock();
  const turn = await taken(new Turns("cli", 1, clock), "a");
  const { agent, ended, asked } = slowAgent();
  turn.begin(agent);
  assert.equal(turn.stopped, null);
  const stop = turn.stop("");
  assert.equal(turn.stopped, "");
  await clock.advance(60_000); // However long it takes: after SIGKILL it has to end.
  assert.ok(asked() === 1 && (await isOpen(stop)));
  ended();
  assert.ok(await isOpen(stop));
  turn.finish();
  await stop;
});

test("a stop does not wait for ever for a disk that hangs", async () => {
  assert.equal(STOP_MS, cliVectors.limits.CLI_STOP_WAIT_SEC * 1000);
  const clock = new HandClock();
  const turn = await taken(new Turns("cli", 1, clock), "a");
  const stop = turn.stop("");
  await clock.advance(2 * STOP_MS - 1);
  assert.ok(await isOpen(stop));
  await clock.advance(1);
  await stop;
});

test("a stop that timed out still ends an agent whose spawn finishes late", async () => {
  const clock = new HandClock();
  const turn = await taken(new Turns("cli", 1, clock), "a");
  const { agent, ended, asked } = slowAgent();
  const stop = turn.stop("");
  await clock.advance(STOP_MS + 1);
  turn.begin(agent);
  await moment();
  assert.equal(asked(), 1);
  ended();
  turn.finish();
  await stop;
});

test("one that is stopped as its agent begins ends that agent", async () => {
  const turn = await taken(new Turns("cli", 1, new HandClock()), "a");
  const { agent, ended, asked } = slowAgent();
  const stop = turn.stop("");
  turn.begin(agent);
  await moment();
  assert.equal(asked(), 1);
  ended();
  turn.finish();
  await stop;
});

test("the end of all is side by side, with the reason, and nobody gets a place any more", async () => {
  const turns = new Turns("cli", 3, new HandClock());
  const agents = await Promise.all(["a", "b"].map(async (sid) => {
    const [turn, agent] = [await taken(turns, sid), slowAgent()];
    turn.begin(agent.agent);
    return { turn, ...agent };
  }));
  const end = turns.endAll("paihuo stopped");
  await moment();
  assert.deepEqual(agents.map(({ asked, turn }) => [asked(), turn.stopped]), [[1, "paihuo stopped"], [1, "paihuo stopped"]]);
  assert.deepEqual((await turns.take("c")).refusal, { status: 503, body: { error: "paihuo is stopping" } });
  assert.equal((await turns.take("a")).refusal?.status, 409);
  for (const { ended, turn } of agents) {
    assert.ok(await isOpen(end));
    ended();
    turn.finish();
  }
  await end;
});
