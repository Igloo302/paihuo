import assert from "node:assert/strict";
import { test } from "node:test";

import { Queue } from "../src/os/queue.ts";

const turn = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));

test("work with the same name comes one after the other, other work at the same time", async () => {
  const queue = new Queue();
  const seen: string[] = [];
  const work = (what: string) => async (): Promise<string> => {
    seen.push(`${what} begins`);
    await turn();
    seen.push(`${what} ends`);
    return what;
  };
  const all = [queue.run("a", work("a1")), queue.run("a", work("a2")), queue.run("b", work("b"))];
  assert.deepEqual(await Promise.all(all), ["a1", "a2", "b"]);
  assert.deepEqual(seen.filter((line) => line.startsWith("a")), ["a1 begins", "a1 ends", "a2 begins", "a2 ends"]);
  assert.ok(seen.indexOf("b begins") < seen.indexOf("a1 ends"));
});

test("an error goes to the one who asked for the work, and the next one begins", async () => {
  const queue = new Queue();
  const fails = queue.run("a", () => Promise.reject(new Error("broken")));
  const throws = queue.run("a", () => {
    throw new Error("at once");
  });
  const next = queue.run("a", async () => "done");
  await assert.rejects(fails, { message: "broken" });
  await assert.rejects(throws, { message: "at once" });
  assert.equal(await next, "done");
  assert.equal(await queue.run("a", async () => "later"), "later");
});
