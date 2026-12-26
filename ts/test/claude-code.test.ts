import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { ClaudeCode, FULL, LEAK, cover, readBack, result, short, use, words } from "./transcript-help.ts";

describe("a conversation of Claude Code", () => {
  test("is what the two have said, and nothing else", async (t) => {
    const one = short();
    one.user([{ type: "text", text: "first" }, { type: "text", text: "second" }]);
    one.says("Bye.");
    one.noise();
    const handoff = await readBack(t, one);
    assert.deepEqual(handoff.turns[0], { role: "user", at: "2026-12-24T01:02:01Z", text: "Hello \u6d3e\u6d3b \u{1f600}" });
    assert.deepEqual(words(handoff).slice(1), ["assistant: Hello yourself.", "user: first\nsecond", "assistant: Bye."]);
    assert.deepEqual(cover(handoff), FULL);
  });

  test("what comes between the words is in parts, in its order", async (t) => {
    const one = new ClaudeCode();
    one.user("Look");
    one.assistant("m1", [{ type: "thinking", thinking: "Hm", signature: LEAK }, use("t1")]);
    one.user(result("t1"));
    one.assistant("m2", [{ type: "thinking", thinking: "", signature: LEAK }, { type: "text", text: "Two files." }]);
    one.assistant("m2", [use("t2", "Read", { path: "a", n: 1.5, id: 5 })]);
    one.user(result("t2", [{ type: "text", text: "one" }, { type: "text", text: "two" }], { is_error: true }));
    one.says("Done.");
    const { turns, ...rest } = await readBack(t, one);
    assert.deepEqual(turns.map(({ role, text, parts }) => [role, text, parts]), [
      ["user", "Look", undefined],
      ["assistant", "Two files.", [
        { type: "thinking", text: "Hm" },
        { type: "tool_call", call_id: "t1", name: "Bash", input: '{"command": "ls"}' },
        { type: "tool_result", call_id: "t1", text: "a\nb" },
        { type: "text" },
        { type: "tool_call", call_id: "t2", name: "Read", input: '{"path": "a", "n": 1.5, "id": 5}' },
        { type: "tool_result", call_id: "t2", text: "one\ntwo", is_error: true },
      ]],
      ["assistant", "Done.", undefined],
    ]);
    assert.equal(rest.coverage, "full");
  });

  test("a long number in a tool call stays what it is", async (t) => {
    const one = short();
    const line = JSON.stringify({ ...use("t1"), input: "INPUT" }).replace('"INPUT"', '{"n":12345678901234567890}');
    one.assistant("m", [use("t1")]);
    const last = one.lines.pop();
    one.lines.push(JSON.stringify(last).replace(JSON.stringify(use("t1")), line));
    const { turns } = await readBack(t, one);
    assert.equal(turns[1]?.parts?.[1]?.["input"], '{"n": 12345678901234567890}');
  });

  test("an answer in several pieces is one answer", async (t) => {
    const one = new ClaudeCode();
    one.user("Who?");
    // A quotation cuts a sentence into blocks. The next message is another one.
    one.assistant("m1", ["It says ", "\u201cx\u201d", ", and no more."].map((text) => ({ type: "text", text })));
    one.says("Really.", "m2");
    assert.deepEqual(words(await readBack(t, one)), ["user: Who?", "assistant: It says \u201cx\u201d, and no more.", "assistant: Really."]);
  });

  test("a message that came while it worked belongs to it", async (t) => {
    const one = new ClaudeCode();
    one.user("Go");
    one.assistant("m1", [use("t1")]);
    one.user(result("t1"));
    one.add("attachment", { attachment: { type: "queued_command", prompt: "Also the other one", commandMode: "prompt", source_uuid: LEAK } });
    one.add("attachment", { attachment: { type: "queued_command", prompt: [{ type: "text", text: "And that" }] } });
    one.add("attachment", { attachment: { type: "queued_command", prompt: `<x>${LEAK}</x>`, commandMode: "task-notification" } });
    one.add("attachment", { attachment: { type: "queued_command", prompt: LEAK, commandMode: "prompt", isMeta: true } });
    one.says("Both.");
    const handoff = await readBack(t, one);
    assert.deepEqual(words(handoff), ["user: Go", "assistant: ", "user: Also the other one", "user: And that", "assistant: Both."]);
    assert.deepEqual(cover(handoff), FULL);
  });
});

describe("what stands in the name of the user", () => {
  test("but comes from the program, is left out", async (t) => {
    const one = new ClaudeCode();
    one.user(`Caveat: ${LEAK}`, { isMeta: true });
    one.user("<command-message>review is running</command-message>\n<command-name>/review</command-name>\n<command-args>the last one</command-args>");
    one.user("<command-name>/cost</command-name>\n<command-message>cost</command-message>\n<command-args></command-args>");
    one.user(`<local-command-stdout>Total cost: ${LEAK}</local-command-stdout>`);
    one.user(`<local-command-stderr>${LEAK}</local-command-stderr>`);
    one.user(`<task-notification>\n<task-id>${LEAK}</task-id>\n</task-notification>`, { origin: { kind: "task-notification" } });
    one.user(`Words of ${LEAK}`, { origin: { kind: "coordinator" } });
    one.user([
      { type: "text", text: `<ide_opened_file>The user opened ${LEAK}</ide_opened_file>` },
      { type: "text", text: `<system-reminder>${LEAK}</system-reminder>\n` },
      { type: "text", text: "Really mine" },
    ]);
    one.user("What is <system-reminder>this</system-reminder>?", { origin: { kind: "human" } });
    const handoff = await readBack(t, one);
    const mine = ["/review the last one", "/cost", "Really mine", "What is <system-reminder>this</system-reminder>?"];
    assert.deepEqual([words(handoff), cover(handoff)], [mine.map((text) => `user: ${text}`), FULL]);
  });

  test("a command of his own has an output", async (t) => {
    const one = new ClaudeCode();
    one.user("<bash-input>git status</bash-input>");
    one.user("<bash-stdout>clean</bash-stdout><bash-stderr></bash-stderr>");
    one.user("Good");
    const { turns, coverage } = await readBack(t, one);
    assert.deepEqual(turns.map(({ text, parts }) => [text, parts]), [
      ["! git status", [{ type: "text" }, { type: "tool_result", text: "clean" }]],
      ["Good", undefined],
    ]);
    assert.equal(coverage, "full");
  });

  test("that he has stopped it is no word of his", async (t) => {
    const one = new ClaudeCode();
    one.user("Count to 1000");
    one.says("1, 2, 3");
    one.user([{ type: "text", text: "[Request interrupted by user]" }], { rowSource: "harness", interruptedByCancel: true });
    one.assistant("x", [{ type: "text", text: "No response requested." }], {
      message: { model: "<synthetic>", id: "x", role: "assistant", content: [{ type: "text", text: `No response ${LEAK}` }] },
    });
    one.user("Enough");
    const { turns, coverage } = await readBack(t, one);
    const interrupted = [{ type: "text" }, { type: "interrupted" }];
    assert.deepEqual(turns.map(({ text, parts }) => [text, parts]), [["Count to 1000", undefined], ["1, 2, 3", interrupted], ["Enough", undefined]]);
    assert.equal(coverage, "full");
  });

  test("an error in the place of an answer is named, without its words", async (t) => {
    const one = new ClaudeCode();
    one.user("Hello?");
    one.assistant("x", [{ type: "text", text: `API Error: request ${LEAK}` }], { isApiErrorMessage: true, apiErrorStatus: 500 });
    const { turns, coverage } = await readBack(t, one);
    assert.deepEqual(turns.map(({ role, text, parts }) => [role, text, parts]), [["user", "Hello?", undefined], ["assistant", "", [{ type: "error" }]]]);
    assert.equal(coverage, "full");
  });
});

describe("what the user says without a message of his own", () => {
  test("answers to questions and plans, and why he has refused something, are marked", async (t) => {
    const one = short();
    const refused = "The user doesn't want to proceed with this tool use. To tell you how to proceed, the user said:\nUSE THE OTHER ONE";
    one.assistant("m1", [use("t1", "AskUserQuestion", { questions: ["Which one?"] })]);
    one.user(result("t1", 'User has answered your questions: "Which one?"="SQLite"'));
    one.assistant("m2", [use("t2", "ExitPlanMode", { plan: "First this" })]);
    one.user(result("t2", "Write the tests first", { is_error: true }));
    one.assistant("m3", [use("t3"), use("t4"), use("t5")]);
    one.user([...result("t3", refused, { is_error: true }), ...result("t4", refused), ...result("t5", "no such file", { is_error: true })]);
    const { turns, coverage } = await readBack(t, one);
    const parts = turns.slice(1).flatMap(({ parts = [] }) => parts);
    assert.deepEqual(parts.slice(1).map(({ type, call_id: id, with_user: mark }) => [type, id, mark]), [
      ["tool_call", "t1", true], ["tool_result", "t1", true],
      ["tool_call", "t2", true], ["tool_result", "t2", true],
      ["tool_call", "t3", undefined], ["tool_call", "t4", undefined], ["tool_call", "t5", undefined],
      ["tool_result", "t3", true], ["tool_result", "t4", undefined], ["tool_result", "t5", undefined],
    ]);
    assert.equal(coverage, "full");
  });

  test("a message that still waits for the agent is missed", async (t) => {
    const waits = "1 message of the user was still waiting for the agent";
    const one = short();
    one.queue("enqueue", { content: "Stop, do the other one first" });
    assert.deepEqual(cover(await readBack(t, one)), ["partial", waits]);
    one.queue("enqueue", { content: "And that" });
    one.queue("enqueue"); // A picture, perhaps.
    assert.deepEqual(cover(await readBack(t, one)), ["partial", "3 messages of the user were still waiting for the agent"]);
    one.queue("dequeue");
    one.queue("remove");
    assert.deepEqual(cover(await readBack(t, one)), ["partial", waits]);
    one.queue("enqueue", { content: "And this" });
    one.queue("popAll"); // He has taken them back, to write on.
    assert.deepEqual(cover(await readBack(t, one)), FULL);
    one.queue("dequeue"); // There is nothing left that could go.
    one.queue("enqueue", { content: `<task-notification>${LEAK}</task-notification>` });
    assert.deepEqual(cover(await readBack(t, one)), FULL);
    one.queue("whisper", { content: "two words" });
    assert.deepEqual(cover(await readBack(t, one)), ["partial", "1 entry of an unknown kind is left out (queue-operation/whisper)"]);
  });

  test("one that the program has sent itself does not wait for ever either", async (t) => {
    const one = short();
    one.queue("enqueue", { content: "Look for news every hour" }); // Nobody has noted that it left.
    one.user("Look for news every hour", { isMeta: true });
    one.says("None.");
    assert.deepEqual(cover(await readBack(t, one)), FULL);
  });

  test("one that leaves the queue is known by its words, or if it has just come", async (t) => {
    const one = short();
    one.queue("enqueue", { content: "Never mind" });
    one.queue("enqueue", { content: `<task-notification>${LEAK}</task-notification>` }); // This one stays.
    one.queue("remove", { content: "Never mind" });
    assert.deepEqual(cover(await readBack(t, one)), FULL);
    one.queue("enqueue", { content: "Go on" });
    one.queue("dequeue");
    one.user("[A note of the program] Go on", { isMeta: true }); // In other words than in the queue.
    one.says("Yes.");
    assert.deepEqual(cover(await readBack(t, one)), FULL);
  });

  test("one that was said after it has waited is there, whatever the queue says", async (t) => {
    const one = short();
    one.user("Yes");
    one.queue("enqueue", { content: "Also the other one" });
    one.queue("enqueue", { content: "Yes" });
    one.add("attachment", { attachment: { type: "queued_command", prompt: "Also the other one", commandMode: "prompt" } });
    one.says("Both.");
    assert.deepEqual(cover(await readBack(t, one)), ["partial", "1 message of the user was still waiting for the agent"]);
    one.user([{ type: "text", text: "Yes" }]);
    assert.deepEqual(cover(await readBack(t, one)), FULL);
    one.user("Yes"); // Once more does not make up for another one.
    one.queue("enqueue", { content: "One more" });
    assert.deepEqual(cover(await readBack(t, one)), ["partial", "1 message of the user was still waiting for the agent"]);
  });

  test("a message of somebody else that came while it worked is none of his", async (t) => {
    const one = short();
    const queued = (more: object, line: object = {}) => {
      one.add("attachment", { attachment: { type: "queued_command", prompt: LEAK, commandMode: "prompt", ...more }, ...line });
    };
    for (const kind of ["peer", "coordinator", "task-notification", "auto-continuation"]) queued({ origin: { kind } });
    queued({}, { origin: { kind: "peer" } });
    queued({ prompt: "Mine", origin: { kind: "human" } });
    const handoff = await readBack(t, one);
    assert.deepEqual([words(handoff).slice(2), cover(handoff)], [["user: Mine"], FULL]);
    queued({ origin: { kind: "dream" } });
    assert.deepEqual(cover(await readBack(t, one)), ["partial", "1 entry of an unknown kind is left out (user/dream)"]);
  });
});

describe("what cannot be told", () => {
  test("words that a known line keeps in another form", async (t) => {
    const lost = "WORDS";
    const text = (more: object) => ({ type: "text", ...more });
    const said = (content: unknown) => ({ message: { id: "x", role: "assistant", content } });
    for (const [kind, type, fields] of [
      ["user", "user", { message: lost }],
      ["user", "user", { message: { role: "user", text: lost } }],
      ["user", "user", { content: lost }],
      ["user", "user", { message: { role: "user", content: text({ text: lost }) } }],
      ["user", "user", { message: { role: "user", content: [lost] } }],
      ["user", "user", { message: { role: "user", content: [[text({ text: lost })]] } }],
      ["user/text", "user", { message: { role: "user", content: [text({ text: { value: lost } })] } }],
      ["user/text", "user", { message: { role: "user", content: [text({ words: lost })] } }],
      ["assistant", "assistant", { message: [lost] }],
      ["assistant", "assistant", said({ text: lost })],
      ["assistant", "assistant", said([lost, 5])],
      ["assistant/text", "assistant", said([text({ content: lost })])],
      ["assistant/thinking", "assistant", said([{ type: "thinking", thinking: [lost], signature: "x" }])],
      ["attachment", "attachment", { attachment: lost }],
      ["attachment/queued_command", "attachment", { attachment: { type: "queued_command", prompt: { text: lost } } }],
      ["attachment/queued_command", "attachment", { attachment: { type: "queued_command", text: lost } }],
    ] as const) {
      const one = short();
      one.add(type, fields);
      one.says("Bye.");
      const handoff = await readBack(t, one);
      const why = `1 entry of an unknown kind is left out (${kind})`;
      assert.deepEqual([words(handoff).length, cover(handoff)], [3, ["partial", why]], JSON.stringify(fields));
    }
  });

  test("results of tools in a form that is not known", async (t) => {
    const one = short();
    one.assistant("m", [use("t1"), use("t2"), use("t3"), use("t4"), use("t5")]);
    one.user(result("t1", [{ type: "tool_reference", tool_name: "Read" }, { type: "tool_reference", tool_name: "Write" }]));
    one.user(result("t2", ""));
    one.user([{ type: "tool_result", tool_use_id: "t3" }]);
    const handoff = await readBack(t, one);
    assert.equal(handoff.turns[1]?.parts?.find(({ type }) => type === "tool_result")?.["text"], "Read\nWrite");
    assert.deepEqual(cover(handoff), FULL);
    one.user(result("t4", [{ type: "text", text: "one" }, { type: "search_result", title: "a title", content: [{ type: "text", text: "a hit" }] }]));
    one.user(result("t5", [{ type: "resource", resource: { uri: "x", text: "words" } }]));
    const hit = [{ type: "web_search_result", title: "a title", url: "x" }];
    one.assistant("m2", [{ type: "web_search_tool_result", tool_use_id: "s1", content: hit }]);
    one.assistant("m2", [{ type: "code_execution_tool_result", tool_use_id: "s2", content: { type: "x", stdout: "words" } }]);
    one.user([{ type: "tool_result", tool_use_id: "s3", output: "words" }]);
    one.assistant("m3", [{ type: "tool_use", id: "t6", name: "Bash", arguments: { command: "ls -l" } }]);
    const hits = "tool_result/search_result, tool_result/resource, web_search_tool_result/web_search_result";
    const kinds = `${hits}, code_execution_tool_result, tool_result, assistant/tool_use`;
    assert.deepEqual(cover(await readBack(t, one)), ["partial", `6 entries of unknown kinds are left out (${kinds})`]);
  });

  test("what the program has begun and not ended", async (t) => {
    const one = short();
    one.user(`<system-reminder>\nThe settings are ${LEAK}`);
    one.user("Mine");
    const handoff = await readBack(t, one);
    assert.equal(words(handoff).at(-1), "user: Mine");
    assert.deepEqual(cover(handoff), ["partial", "1 entry of an unknown kind is left out (user/text)"]);
  });

  test("a line that is still being written, or was never finished", async (t) => {
    const half = short();
    half.user("One more");
    const text = half.text();
    half.text = () => text.slice(0, -20);
    const handoff = await readBack(t, half);
    assert.deepEqual([words(handoff).length, cover(handoff)], [2, ["partial", "its last line is still being written"]]);

    const whole = short(); // Only the end of the line is missing.
    const all = whole.text();
    whole.text = () => all.slice(0, -1);
    assert.deepEqual(cover(await readBack(t, whole)), FULL);

    const broken = short();
    broken.lines.push('{"type": "user", "mess', "[]", "5", "");
    broken.user("Again");
    const after = await readBack(t, broken);
    assert.deepEqual([words(after).at(-1), cover(after)], ["user: Again", ["partial", "3 lines of its file cannot be read"]]);
  });

  test("unknown kinds count if they may have words", async (t) => {
    const one = short();
    one.lines.push({ type: "pulse", count: 5, mode: "x" }, { type: "aside", content: "yes" }, { type: "aside", body: { note: "two words" } });
    one.add("attachment", { attachment: { type: "gauge", used: 5 } });
    one.add("attachment", { attachment: { type: "letter", text: "hm" } });
    one.add("whisper", { message: { role: "user", content: "psst" } });
    one.assistant("m", [{ type: "poem", lines: ["roses are red"] }, { type: "redacted_thinking", data: LEAK }]);
    one.user("x", { origin: { kind: "dream" } });
    one.user([{ type: "hologram", content: "words" }]);
    one.user("Something that nobody has typed", { rowSource: "harness" });
    one.says("Yes.");
    const handoff = await readBack(t, one);
    const kinds = "aside, attachment/letter, whisper, assistant/poem, user/dream, user/hologram, user/harness";
    assert.deepEqual(cover(handoff), ["partial", `8 entries of unknown kinds are left out (${kinds})`]);
    assert.equal(words(handoff).at(-1), "assistant: Yes.");
  });

  test("one on a branch that does not count is not missed", async (t) => {
    const one = short();
    const { last } = one;
    one.add("whisper", { message: { role: "user", content: "psst" } });
    one.last = last;
    one.says("Yes.");
    assert.deepEqual(cover(await readBack(t, one)), FULL);
  });

  test("the name of a kind may be anything", async (t) => {
    const one = short();
    for (const type of ["a\nb", "x".repeat(5000), "", 5, null, ...Array.from({ length: 20 }, (_, n) => `kind${n}`)]) {
      one.lines.push({ type, text: "words" });
    }
    const { reason } = await readBack(t, one);
    const names = Array.from({ length: 9 }, (_, n) => `kind${n}`).join(", ");
    assert.equal(reason, `25 entries of unknown kinds are left out (without a name, ${names} and 11 more)`);
  });

  test("pictures and other files stay where they are", async (t) => {
    const one = short();
    const source = { type: "base64", media_type: "image/png", data: LEAK };
    one.user([{ type: "text", text: "Look" }, { type: "image", source }, { type: "document", title: LEAK, source: { ...source, media_type: "application/pdf" } }]);
    one.user([{ type: "image", source }]);
    one.assistant("m", [use("t1", "Read")]);
    one.user(result("t1", [{ type: "image", source }]));
    const handoff = await readBack(t, one);
    assert.deepEqual(handoff.turns.slice(2).map(({ text, parts }) => [text, parts?.map(({ type }) => type)]), [
      ["Look", ["text", "image", "document"]],
      ["", ["image"]],
      ["", ["tool_call", "tool_result", "image"]],
    ]);
    assert.deepEqual(cover(handoff), ["partial", "3 pictures or other files that the user has sent are left out"]);
  });

  test("odd values are no reason to fail", async (t) => {
    const one = short();
    const odd = [null, 5, "", "x", [], {}, [null], [5], [[]], [{}], [{ type: 5 }], [{ type: "text" }], [{ type: "text", text: 5 }], { content: {} }];
    for (const value of odd) {
      const { last } = one;
      one.add("user", { message: value });
      one.add("user", { message: { role: "user", content: value } });
      one.add("assistant", { message: value, isMeta: value, origin: value });
      one.add("assistant", { message: { content: value, model: value, id: value } });
      one.add("attachment", { attachment: value });
      one.add("attachment", { attachment: { type: "queued_command", prompt: value, commandMode: "prompt" } });
      one.lines.push({ type: "user", uuid: value, parentUuid: value, message: { content: "x" } }, { uuid: value }, { timestamp: value });
      one.last = last;
      one.add("user", { timestamp: value, message: { role: "user", content: [{ type: "tool_result", tool_use_id: value, content: value }] } });
    }
    one.says("Still here.");
    const handoff = await readBack(t, one);
    assert.equal(words(handoff)[0], "user: Hello \u6d3e\u6d3b \u{1f600}");
    assert.equal(words(handoff).at(-1), "assistant: Still here.");
  });
});
