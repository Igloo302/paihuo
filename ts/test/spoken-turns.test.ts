import assert from "node:assert/strict";
import { test } from "node:test";

import { Gaps } from "../src/core/gaps.ts";
import { SpokenTurns } from "../src/core/spoken-turns.ts";

const parsed = (turns: SpokenTurns): unknown[] => turns.written().map((line) => JSON.parse(line) as unknown);
/** Short names for what is left. */
const shapes = (turns: SpokenTurns): string[] =>
  (parsed(turns) as { text: string; parts?: { type: string; text?: string }[] }[]).map(({ text, parts = [] }) => {
    return [text.slice(0, 3), ...parts.map(({ type, text: said }) => said?.slice(0, 3) ?? type)].join(" ");
  });

test("words begin a turn, and what is not said belongs to the words before it", () => {
  const turns = new SpokenTurns(new Gaps());
  turns.add({ type: "interrupted" }); // Nobody has said anything that it could belong to.
  turns.say("user", "one", "2026-12-24T01:02:03Z");
  turns.addTo("assistant", { type: "x" }, null);
  turns.say("assistant", "two", null, "m");
  turns.say("assistant", " more", null, "m");
  turns.add({ type: "y" });
  turns.say("assistant", "three", null, "m");
  turns.say("assistant", "four", null, "n");
  turns.say("assistant", "five");
  assert.deepEqual(parsed(turns), [
    { role: "user", at: "2026-12-24T01:02:03Z", text: "one" },
    { role: "assistant", text: "two more", parts: [{ type: "x" }, { type: "text" }, { type: "y" }] },
    { role: "assistant", text: "three" },
    { role: "assistant", text: "four" },
    { role: "assistant", text: "five" },
  ]);
  assert.equal(turns.written()[1], '{"role":"assistant","text":"two more","parts":[{"type":"x"},{"type":"text"},{"type":"y"}]}');
});

test("half a character does not break the file", () => {
  const turns = new SpokenTurns(new Gaps());
  turns.say("user", "\ud83d and \u{1f600}");
  turns.addTo("assistant", { type: "tool_result", text: "\ude00" }, null);
  assert.deepEqual(parsed(turns), [
    { role: "user", text: "\ufffd and \u{1f600}" },
    { role: "assistant", text: "", parts: [{ type: "tool_result", text: "\ufffd" }] },
  ]);
});

test("turns can be taken back to a mark", () => {
  const turns = new SpokenTurns(new Gaps());
  turns.say("user", "one");
  const mark = turns.mark();
  turns.addTo("user", { type: "x" }, null); // After a mark, nothing goes to a turn before it.
  turns.say("user", "two");
  turns.cutBack(mark);
  turns.say("user", "three");
  assert.deepEqual(shapes(turns), ["one", "thr"]);
  turns.cutBack(0);
  assert.deepEqual([shapes(turns), turns.count], [[], 0]);
});

test("if it is too much, first the oldest parts go, and then the oldest words", () => {
  const long = (char: string): string => char.repeat(1000);
  const part = (char: string) => ({ type: "tool_result", text: long(char) });
  const gaps = new Gaps();
  const turns = new SpokenTurns(gaps, 5000);
  turns.say("user", long("a"));
  turns.say("assistant", long("b"));
  for (const char of ["1", "2", "3"]) turns.add(part(char));
  assert.deepEqual(shapes(turns), ["aaa", "bbb text 222 333"]);
  turns.say("user", long("c"));
  turns.say("assistant", long("d"));
  assert.deepEqual(shapes(turns), ["aaa", "bbb", "ccc", "ddd"]);
  turns.add(part("4"));
  assert.deepEqual(shapes(turns), ["aaa", "bbb", "ccc", "ddd"]);
  turns.say("user", long("e"));
  turns.say("user", long("f"));
  assert.deepEqual(shapes(turns), ["ccc", "ddd", "eee", "fff"]);
  assert.ok(Buffer.byteLength(turns.written().join()) <= 5000);
  assert.equal(
    gaps.reason(),
    "the oldest 4 thoughts, tool calls and results are left out, because a file has at most 50 MB; " +
      "the oldest 2 turns are left out, because a file has at most 50 MB",
  );
});

test("one turn that is too much by itself leaves nothing", () => {
  const gaps = new Gaps();
  const turns = new SpokenTurns(gaps, 1000);
  turns.say("user", "one");
  turns.say("user", "x".repeat(2000));
  assert.deepEqual(shapes(turns), []);
  turns.say("user", "two");
  assert.deepEqual(shapes(turns), ["two"]);
  assert.match(gaps.reason() ?? "", /^the oldest 2 turns are left out/);
  turns.say("assistant", "x".repeat(2000), null, "m");
  turns.say("assistant", "end", null, "m"); // More of a message whose beginning is gone.
  assert.deepEqual(shapes(turns), ["end"]);
});

test("the turn that is there gives up its parts, and not its words", () => {
  const turns = new SpokenTurns(new Gaps(), 1500);
  turns.say("user", "one");
  turns.say("assistant", "two");
  for (const char of ["1", "2", "3"]) turns.add({ type: "tool_result", text: char.repeat(2000) });
  turns.add({ type: "tool_result", text: "444" });
  assert.deepEqual(shapes(turns), ["one", "two text 444"]);
  // Also after its own words have needed the room of others.
  turns.say("assistant", "x".repeat(1000), null, "m");
  turns.say("assistant", "y".repeat(600), null, "n");
  turns.add({ type: "tool_result", text: "5".repeat(2000) });
  assert.deepEqual(shapes(turns), ["yyy"]);
});

test("a message in several pieces stays one, also if others had to make room for it", () => {
  const turns = new SpokenTurns(new Gaps(), 1500);
  turns.say("user", "x".repeat(1000));
  turns.say("assistant", "y".repeat(600), null, "m");
  turns.say("assistant", "end", null, "m");
  assert.deepEqual(parsed(turns), [{ role: "assistant", text: `${"y".repeat(600)}end` }]);
});

test("many small parts do not take long to let go", () => {
  const turns = new SpokenTurns(new Gaps(), 100_000);
  const began = performance.now();
  turns.say("assistant", "x");
  for (let n = 0; n < 300_000; n += 1) turns.add({ type: "tool_result", text: `${n}` });
  assert.ok(performance.now() - began < 10_000);
  assert.match(shapes(turns)[0] ?? "", / 299999$|299$/);
});

test("many turns that are taken back one by one do not take long", () => {
  const turns = new SpokenTurns(new Gaps());
  for (let n = 0; n < 200_000; n += 1) turns.say("user", "x");
  const began = performance.now();
  for (let n = 0; n < 5000; n += 1) {
    const mark = turns.mark();
    turns.say("user", "y");
    turns.cutBack(mark);
  }
  assert.ok(performance.now() - began < 500);
  assert.equal(turns.count, 200_000);
});

test("reasons have numbers and names, and there is none if nothing is missing", () => {
  const gaps = new Gaps();
  assert.equal(gaps.reason(), null);
  gaps.count("unreadable");
  gaps.count("pictures");
  gaps.note("a reason");
  gaps.note("a reason");
  gaps.unknown("x");
  assert.equal(
    gaps.reason(),
    "a reason; 1 entry of an unknown kind is left out (x); 1 line of its file cannot be read; " +
      "1 picture or other file that the user has sent is left out",
  );
});
