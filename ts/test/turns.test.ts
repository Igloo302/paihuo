import assert from "node:assert/strict";
import { test } from "node:test";

import { STOP_MS, Turns } from "../src/core/turns.ts";
import type { Turn } from "../src/core/turns.ts";
import { HandClock } from "../src/os/clock.ts";
import type { Agent, HowEnded } from "../src/os/process.ts";
import { cliVectors } from "./cli-help.ts";
import { turn as moment } from "./store-help.ts";

function taken(turns: Turns, sid: string): Turn {
  const { turn, refusal } = turns.take(sid);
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

test("so many places, one for each session, and each is free again at once", () => {
  const turns = new Turns("cli", 2, new HandClock());
  const [one] = [taken(turns, "a"), taken(turns, "b")];
  assert.deepEqual(turns.take("a").refusal, { status: 409, body: { error: "cli turn in progress" } });
  assert.deepEqual(turns.take("c").refusal, { status: 429, body: { error: "cli concurrency limit" } });
  turns.free(one);
  assert.equal(turns.get("a"), undefined);
  const next = taken(turns, "a");
  turns.free(one); // The late end of an earlier turn takes no place away.
  assert.equal(turns.get("a"), next);
});

test("a stop waits for the agent, and then for the end to be recorded", async () => {
  const clock = new HandClock();
  const turn = taken(new Turns("cli", 1, clock), "a");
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
  const turn = taken(new Turns("cli", 1, clock), "a");
  const stop = turn.stop("");
  await clock.advance(2 * STOP_MS - 1);
  assert.ok(await isOpen(stop));
  await clock.advance(1);
  await stop;
});

test("one that is stopped as its agent begins ends that agent", async () => {
  const turn = taken(new Turns("cli", 1, new HandClock()), "a");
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
  const agents = ["a", "b"].map((sid) => {
    const [turn, agent] = [taken(turns, sid), slowAgent()];
    turn.begin(agent.agent);
    return { turn, ...agent };
  });
  const end = turns.endAll("paihuo stopped");
  await moment();
  assert.deepEqual(agents.map(({ asked, turn }) => [asked(), turn.stopped]), [[1, "paihuo stopped"], [1, "paihuo stopped"]]);
  assert.deepEqual(turns.take("c").refusal, { status: 503, body: { error: "paihuo is stopping" } });
  assert.equal(turns.take("a").refusal?.status, 409);
  for (const { ended, turn } of agents) {
    assert.ok(await isOpen(end));
    ended();
    turn.finish();
  }
  await end;
});
