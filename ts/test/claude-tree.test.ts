import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { ClaudeCode, FULL, LEAK, cover, readBack, result, short, use, words } from "./transcript-help.ts";

describe("the last main line", () => {
  test("of an edited conversation, without the branches", async (t) => {
    const one = new ClaudeCode();
    one.user("Hello");
    const before = one.says("Yes?");
    one.user("Wrong question");
    one.says("Wrong answer");
    one.last = before;
    one.user("Right question");
    const right = one.says("Right answer");
    one.last = before;
    one.add("user", { isSidechain: true, message: { role: "user", content: "for somebody else" } });
    one.add("assistant", { isSidechain: true, message: { role: "assistant", content: [{ type: "text", text: "side" }] } });
    one.last = right;
    one.add("system", { subtype: "turn_duration", durationMs: 5 });
    one.last = null;
    one.add("system", { subtype: "bridge_status", content: "an orphan" });
    const handoff = await readBack(t, one);
    assert.deepEqual(words(handoff), ["user: Hello", "assistant: Yes?", "user: Right question", "assistant: Right answer"]);
    assert.deepEqual(cover(handoff), FULL);
  });

  test("the results of calls side by side do not hang on it, and belong to it", async (t) => {
    const one = new ClaudeCode();
    one.user("Both");
    const first = one.assistant("m1", [{ type: "text", text: "I look." }, use("t1")]);
    const second = one.assistant("m1", [use("t2")]);
    one.last = first;
    one.user(result("t1", "one"));
    // More of the same answer, on a line of its own that nothing hangs on.
    one.last = second;
    one.assistant("m1", [{ type: "text", text: "And on." }]);
    one.last = second;
    one.user(result("t2", "two"));
    one.says("Two.");
    const { turns } = await readBack(t, one);
    const parts = turns.map(({ text, parts = [] }) => [text, parts.map(({ type, text: said }) => said ?? type)]);
    assert.deepEqual(parts, [
      ["Both", []],
      ["I look.", ["text", "tool_call", "tool_call", "one"]],
      ["And on.", ["text", "two"]],
      ["Two.", []],
    ]);
  });

  test("a result from another branch does not count if there is one", async (t) => {
    const one = new ClaudeCode();
    one.user("Try");
    const call = one.assistant("m1", [use("t1")]);
    one.user(result("t1", "refused"));
    one.last = call;
    one.user(result("t1", "done"));
    one.says("Fine.");
    const { turns } = await readBack(t, one);
    assert.deepEqual(turns[1]?.parts?.map(({ type, text }) => text ?? type), ["tool_call", "done", "text"]);
  });

  test("a line that is there twice counts once, and a circle has an end", async (t) => {
    const one = short();
    const [question] = one.lines;
    one.lines.push({ ...(question as object), parentUuid: one.last });
    assert.deepEqual(words(await readBack(t, one)), ["user: Hello \u6d3e\u6d3b \u{1f600}", "assistant: Hello yourself."]);
    const circle = short();
    circle.lines[0] = { ...(circle.lines[0] as object), parentUuid: circle.last };
    const handoff = await readBack(t, circle);
    assert.equal(handoff.turns.length, 2);
    assert.deepEqual(cover(handoff), ["partial", "its lines are not in their order; what came before was not found in its file"]);
  });

  test("what came before a line that is missing is missing, too", async (t) => {
    const one = new ClaudeCode();
    one.last = "00000000-0000-4000-8000-00000000dead";
    one.user("And then?");
    one.says("Nothing.");
    const handoff = await readBack(t, one);
    assert.deepEqual(words(handoff), ["user: And then?", "assistant: Nothing."]);
    assert.deepEqual(cover(handoff), ["partial", "what came before was not found in its file"]);
  });

  test("a line that does not say what came before it is no beginning", async (t) => {
    for (const parentUuid of [undefined, 5, { uuid: "x" }]) {
      const one = short();
      one.user("And then?", { parentUuid });
      const handoff = await readBack(t, one);
      assert.deepEqual([words(handoff), cover(handoff)], [["user: And then?"], ["partial", "what came before was not found in its file"]]);
    }
    const nameless = short();
    nameless.user("Who?", { uuid: "" }); // Nothing can hang on it.
    nameless.user("And then?", { parentUuid: undefined });
    assert.deepEqual(words(await readBack(t, nameless)), ["user: And then?"]);
  });

  test("does not take the words of a conversation on the side that it hangs on", async (t) => {
    const one = short();
    one.user(`for somebody else ${LEAK}`, { isSidechain: true });
    one.assistant("s", [{ type: "text", text: LEAK }], { isSidechain: true });
    one.user("Go on");
    const handoff = await readBack(t, one);
    assert.deepEqual(words(handoff).slice(1), ["assistant: Hello yourself.", "user: Go on"]);
    assert.deepEqual(cover(handoff), ["partial", "a conversation on the side is in the middle of it, and is left out"]);
  });

  test("goes on to what hangs on its last message", async (t) => {
    const one = short();
    one.add("system", { subtype: "turn_duration", durationMs: 5 });
    one.add("whisper", { message: { role: "user", content: "psst" } });
    assert.deepEqual(cover(await readBack(t, one)), ["partial", "1 entry of an unknown kind is left out (whisper)"]);
  });
});

describe("a line in the middle that cannot be read", () => {
  const UNREAD = "1 line of its file cannot be read";
  const BY_PLACE = "what came before a missing line was taken from its place in the file";

  /** Changes the line that was added last. */
  function change(one: ClaudeCode, make: (line: string) => string): void {
    one.lines.push(make(JSON.stringify(one.lines.pop())));
  }

  test("takes only itself away", async (t) => {
    const one = short();
    one.user("Lost");
    change(one, (line) => line.slice(0, 150));
    one.says("Found.");
    const handoff = await readBack(t, one);
    assert.deepEqual(words(handoff).slice(1), ["assistant: Hello yourself.", "assistant: Found."]);
    assert.deepEqual(cover(handoff), ["partial", UNREAD]);
  });

  test("nor does one that is too long", async (t) => {
    const one = short();
    one.assistant("m1", [use("t1", "Read")]);
    one.user(result("t1", "x".repeat(33_000_000)));
    one.says("A large file.");
    const handoff = await readBack(t, one);
    assert.deepEqual(words(handoff).slice(1), ["assistant: Hello yourself.", "assistant: A large file."]);
    assert.deepEqual(cover(handoff), ["partial", "1 line of its file is longer than 32 MB"]);
  });

  test("still tells what it hung on, also if others stand between them", async (t) => {
    const one = new ClaudeCode();
    one.user("Hello");
    const before = one.says("Yes?");
    one.user("Wrong question");
    const wrong = one.says("Wrong answer");
    one.last = before;
    one.user("Right question");
    change(one, (line) => line.slice(0, 150));
    const lost = one.last;
    one.last = wrong;
    one.user("On the side", { isSidechain: true });
    change(one, (line) => line.slice(0, 150));
    one.last = lost;
    one.lines.push('{"type":"mode", "x');
    one.says("Right answer");
    const handoff = await readBack(t, one);
    assert.deepEqual(words(handoff), ["user: Hello", "assistant: Yes?", "assistant: Right answer"]);
    assert.deepEqual(cover(handoff), ["partial", "3 lines of its file cannot be read"]);
  });

  test("if it tells nothing, the last words before it count, and it says so", async (t) => {
    const one = short();
    one.last = null;
    one.add("system", { subtype: "bridge_status", content: "an orphan" });
    one.user("Lost");
    change(one, () => "rubbish");
    one.lines.push("more rubbish");
    one.says("Found.");
    const handoff = await readBack(t, one);
    assert.deepEqual(words(handoff).slice(1), ["assistant: Hello yourself.", "assistant: Found."]);
    assert.deepEqual(cover(handoff), ["partial", `${BY_PLACE}; 2 lines of its file cannot be read`]);
    const first = new ClaudeCode();
    first.user("Lost");
    change(first, () => "rubbish");
    first.says("Found.");
    const alone = await readBack(t, first);
    assert.deepEqual([words(alone), cover(alone)], [["assistant: Found."], ["partial", UNREAD]]);
  });

  test("the last one counts, too", async (t) => {
    const one = short();
    one.user("x".repeat(33_000_000));
    const handoff = await readBack(t, one);
    assert.deepEqual([words(handoff).length, cover(handoff)], [2, ["partial", "1 line of its file is longer than 32 MB"]]);
  });
});

describe("after a compaction", () => {
  const SUMMARY = "This session is being continued from a previous conversation that ran out of context. We said hello.";

  function compacted(before: string | null, more: object, summary = SUMMARY): ClaudeCode {
    const one = short();
    const logicalParentUuid = before ?? one.last;
    one.last = null;
    one.add("system", { subtype: "compact_boundary", content: "Conversation compacted", logicalParentUuid });
    one.user(summary, more);
    one.user("Go on");
    one.says("Gladly.");
    return one;
  }

  test("the words themselves count, and not the summary", async (t) => {
    const flags = { isCompactSummary: true, isVisibleInTranscriptOnly: true };
    const handoff = await readBack(t, compacted(null, flags, `In short, ${LEAK}`));
    assert.deepEqual(words(handoff).slice(1), ["assistant: Hello yourself.", "user: Go on", "assistant: Gladly."]);
    assert.deepEqual(cover(handoff), FULL);
  });

  test("if they are not there, it says so", async (t) => {
    const why = "it begins with a summary, and what that stands for is not in its file";
    const gone = "00000000-0000-4000-8000-00000000dead";
    const said = ["user: Go on", "assistant: Gladly."];
    const flagged = await readBack(t, compacted(gone, { isCompactSummary: true }));
    assert.deepEqual([words(flagged), cover(flagged)], [said, ["partial", why]]);
    // Nothing but its words says that this one is a summary. The user may have pasted it.
    const plain = await readBack(t, compacted(gone, {}));
    assert.deepEqual([words(plain), cover(plain)], [[`user: ${SUMMARY}`, ...said], ["partial", why]]);
    const old = new ClaudeCode(); // Of a version that has begun a new file.
    old.user(SUMMARY, { isCompactSummary: true });
    old.user("Go on");
    assert.deepEqual(cover(await readBack(t, old)), ["partial", why]);
  });
});
