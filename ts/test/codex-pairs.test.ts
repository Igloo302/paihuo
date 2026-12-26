import assert from "node:assert/strict";
import { test } from "node:test";

import { Pairs } from "../src/core/codex-pairs.ts";

test("a message in both forms is not missed, whichever comes first", () => {
  const pairs = new Pairs();
  pairs.take(null, "one");
  pairs.see(null, "one");
  pairs.see("b", "two");
  pairs.take("b", "two, in other words");
  assert.equal(pairs.missing, 0);
  pairs.see(null, "two"); // It has made up for one already.
  assert.equal(pairs.missing, 1);
});

test("one form may have more lines than the other, but not fewer", () => {
  for (const [taken, seen, missing] of [
    ["a\nb\nc", "a\n\nc", 0], ["a <x>note</x>", "a", 0], ["a\nc", "a\nb\nc", 1], ["b\na", "a\nb", 1], ["", "a", 1],
  ] as const) {
    const pairs = new Pairs();
    pairs.take(null, taken);
    pairs.see(null, seen);
    assert.equal(pairs.missing, missing, seen);
  }
});

test("many that are alone are counted, and do not hide the next one", () => {
  const [taken, seen] = [new Pairs(), new Pairs()];
  for (let n = 0; n < 50; n += 1) {
    taken.take(null, `taken ${n}.`);
    seen.see(null, `seen ${n}.`);
  }
  taken.see(null, "taken 49.");
  assert.deepEqual([taken.missing, seen.missing], [0, 50]);
});

test("a very long thread without pairs does not take long", () => {
  const pairs = new Pairs();
  const began = performance.now();
  for (let n = 0; n < 20_000; n += 1) {
    pairs.take(null, `an answer with the number ${n}`);
    pairs.see(null, `another one, ${n}`);
  }
  assert.equal(pairs.missing, 20_000);
  assert.ok(performance.now() - began < 15_000); // 0.1 s, or half a minute if each looks at all others.
});
