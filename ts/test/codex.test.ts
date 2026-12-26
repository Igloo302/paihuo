import assert from "node:assert/strict";
import { symlinkSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";

import { Codex, FULL, ID, LEAK, OTHER_ID, codexPath, cover, installed, readBack, words } from "./transcript-help.ts";

const ROLLOUTS = ["aaaaaaaa-0000-7000-8000-000000000001", "aaaaaaaa-0000-7000-8000-000000000002"] as const;

describe("a thread of Codex", () => {
  for (const legacy of [false, true]) {
    test(`is what the two have said, and nothing else, ${legacy ? "as it used to be kept" : "as it is kept today"}`, async (t) => {
      const one = new Codex({ legacy });
      one.turn("Hello \u6d3e\u6d3b \u{1f600}", "Hello yourself.");
      one.turn("Hello \u6d3e\u6d3b \u{1f600}", "Again?");
      const handoff = await readBack(t, one);
      assert.deepEqual(handoff.turns[1]?.role, "assistant");
      assert.match(handoff.turns[1]?.at ?? "", /^2026-12-24T01:02:\d\dZ$/);
      const hello = "user: Hello \u6d3e\u6d3b \u{1f600}";
      assert.deepEqual(words(handoff), [hello, "assistant: Hello yourself.", hello, "assistant: Again?"]);
      assert.deepEqual(cover(handoff), FULL);
    });
  }

  test("what comes between the words is in parts, in its order", async (t) => {
    const one = new Codex();
    one.begin();
    one.user("Look");
    one.item("reasoning", { summary: [{ type: "summary_text", text: "Hm" }], encrypted_content: LEAK });
    one.item("reasoning", { summary: [], encrypted_content: LEAK });
    one.says("I look.");
    one.item("function_call", { name: "shell", arguments: '{"cmd":"ls"}', call_id: "c1" });
    one.item("custom_tool_call", { name: "patch", input: "*** Begin", call_id: "c2", status: "completed" });
    one.item("local_shell_call", { action: { type: "exec", command: ["ls", "-l"] }, call_id: "c3" });
    one.item("web_search_call", { action: { type: "search", query: "x" } });
    one.item("function_call_output", { call_id: "c1", output: "a\nb" });
    one.item("custom_tool_call_output", { call_id: "c2", output: [{ type: "input_text", text: "ok" }, { type: "input_image", image_url: `data:${LEAK}` }] });
    one.completed("CommandExecution", { command: ["ls"], aggregated_output: `a ${LEAK}` });
    one.completed("Reasoning", { summary_text: [LEAK] });
    one.item("compaction", { encrypted_content: LEAK });
    one.says("Two files.");
    one.event("turn_aborted", { reason: "replaced" }); // Not by the user.
    one.event("turn_aborted", { reason: "interrupted" });
    const { turns, coverage } = await readBack(t, one);
    assert.deepEqual(turns.map(({ role, text, parts }) => [role, text, parts]), [
      ["user", "Look", undefined],
      ["assistant", "I look.", [
        { type: "thinking", text: "Hm" },
        { type: "text" },
        { type: "tool_call", call_id: "c1", name: "shell", input: '{"cmd":"ls"}' },
        { type: "tool_call", call_id: "c2", name: "patch", input: "*** Begin" },
        { type: "tool_call", call_id: "c3", name: "local_shell_call", input: '{"type": "exec", "command": ["ls", "-l"]}' },
        { type: "tool_call", name: "web_search_call", input: '{"type": "search", "query": "x"}' },
        { type: "tool_result", call_id: "c1", text: "a\nb" },
        { type: "tool_result", call_id: "c2", text: "ok" },
        { type: "image" },
      ]],
      ["assistant", "Two files.", [{ type: "text" }, { type: "interrupted" }]],
    ]);
    assert.equal(coverage, "full");
  });

  test("each message of the user is a turn, also one without words", async (t) => {
    const one = new Codex();
    one.begin();
    one.user("Look");
    one.completed("UserMessage", { content: [{ type: "local_image", path: LEAK }] });
    const { turns } = await readBack(t, one);
    assert.deepEqual(turns.map(({ text, parts }) => [text, parts]), [["Look", undefined], ["", [{ type: "image" }]]]);
  });

  test("settings that once came as messages of the user are left out", async (t) => {
    const one = new Codex({ legacy: true });
    one.event("user_message", { message: `<environment_context>${LEAK}`, kind: "environment_context" });
    one.user("Hello", { kind: "plain" });
    const handoff = await readBack(t, one);
    assert.deepEqual([words(handoff), cover(handoff)], [["user: Hello"], FULL]);
  });

  test("turns that he has taken back are gone", async (t) => {
    const one = new Codex({ legacy: true });
    one.turn("one", "1");
    one.turn("two", "2");
    one.turn("three", "3");
    one.event("thread_rolled_back", { num_turns: 2 });
    one.turn("two, but better", "2.0");
    const said = ["user: one", "assistant: 1", "user: two, but better", "assistant: 2.0"];
    const handoff = await readBack(t, one);
    assert.deepEqual([words(handoff), cover(handoff)], [said, FULL]);

    const old = new Codex({ legacy: true }); // Without a line for the beginning of a turn.
    for (const [asked, answered] of [["one", "1"], ["two", "2"], ["three", "3"]] as const) {
      old.user(asked);
      old.says(answered);
    }
    old.event("thread_rolled_back", { num_turns: 1 });
    old.event("thread_rolled_back", { num_turns: 0 });
    assert.deepEqual(words(await readBack(t, old)), ["user: one", "assistant: 1", "user: two", "assistant: 2"]);
    old.event("thread_rolled_back", { num_turns: 99 });
    old.user("anew");
    assert.deepEqual(words(await readBack(t, old)), ["user: anew"]);
    for (const count of ["all", -1]) old.event("thread_rolled_back", { num_turns: count });
    assert.deepEqual(cover(await readBack(t, old)), ["partial", "2 entries of unknown kinds are left out (event_msg/thread_rolled_back)"]);
  });

  test("a turn in which he has said nothing goes with those before it", async (t) => {
    const one = new Codex({ legacy: true });
    one.turn("one", "1");
    one.turn("taken back", "2");
    one.begin(); // He has only asked for a summary.
    one.add("compacted", { message: LEAK });
    one.end();
    one.event("thread_rolled_back", { num_turns: 1 });
    one.turn("three", "3");
    const handoff = await readBack(t, one);
    assert.deepEqual([words(handoff), cover(handoff)], [["user: one", "assistant: 1", "user: three", "assistant: 3"], FULL]);
  });

  test("of a turn with several messages nobody can tell how much he has taken back", async (t) => {
    const one = new Codex({ legacy: true });
    one.turn("one", "1");
    one.begin();
    one.user("two");
    one.user("and that");
    one.end();
    one.event("thread_rolled_back", { num_turns: 1 });
    one.turn("three", "3");
    const handoff = await readBack(t, one);
    assert.deepEqual(words(handoff), ["user: one", "assistant: 1", "user: three", "assistant: 3"]);
    assert.deepEqual(cover(handoff), ["partial", "how much the user has taken back cannot be told exactly"]);
  });

  test("an error in the place of an answer is named, without its words", async (t) => {
    const one = new Codex();
    one.begin();
    one.user("Help");
    one.event("error", { message: `You have hit ${LEAK}` });
    one.event("task_complete", { last_agent_message: null, error: { message: LEAK } });
    one.begin();
    one.user("Still there?");
    one.event("task_complete", { last_agent_message: null, error: { message: LEAK } });
    one.turn("Now?", "Yes.");
    one.event("error", { message: `Nobody has asked for ${LEAK}` });
    const { turns, coverage } = await readBack(t, one);
    const error = ["assistant", "", [{ type: "error" }]];
    assert.deepEqual(turns.map(({ role, text, parts }) => [role, text, parts]), [
      ["user", "Help", undefined], error, ["user", "Still there?", undefined], error, ["user", "Now?", undefined], ["assistant", "Yes.", undefined],
    ]);
    assert.equal(coverage, "full");
  });

  test("what he has answered to a question is marked", async (t) => {
    const one = new Codex();
    one.user("Go");
    one.item("function_call", { name: "request_user_input", arguments: '{"questions":["Which one?"]}', call_id: "c1" });
    one.item("function_call_output", { call_id: "c1", output: '{"answers":{"x":["SQLite"]}}' });
    one.item("function_call", { name: "shell", arguments: "{}", call_id: "c2" });
    one.item("function_call_output", { call_id: "c2", output: "ok" });
    const { turns } = await readBack(t, one);
    assert.deepEqual(turns[1]?.parts?.map(({ call_id: id, with_user: mark }) => [id, mark]), [["c1", true], ["c1", true], ["c2", undefined], ["c2", undefined]]);
  });

  test("a summary does not take the place of the words", async (t) => {
    const one = new Codex();
    one.turn("Hello", "Hello yourself.");
    one.add("compacted", { message: `We said ${LEAK}`, replacement_history: [{ type: "message", role: "user", content: [] }] });
    one.turn("Go on", "Gladly.");
    const handoff = await readBack(t, one);
    assert.deepEqual([words(handoff).length, cover(handoff)], [4, FULL]);
    const cut = new Codex();
    cut.add("compacted", { message: `We said ${LEAK}` });
    cut.turn("Go on", "Gladly.");
    const why = "it begins with a summary, and what that stands for is not in its file";
    assert.deepEqual(cover(await readBack(t, cut)), ["partial", why]);
  });

  test("a message that is noted down in both ways counts once", async (t) => {
    const one = new Codex();
    one.user("Yes");
    one.event("user_message", { message: "Yes" });
    one.says("Really?");
    one.event("user_message", { message: "Yes" });
    one.user("Yes");
    one.user("Yes");
    one.user("Yes"); // He has said it three times.
    assert.deepEqual(words(await readBack(t, one)), ["user: Yes", "assistant: Really?", "user: Yes", "user: Yes", "user: Yes"]);
  });
});

describe("a thread that goes on from another one", () => {
  const base = (thread: string, bytes: number) => ({ history_base: { thread_id: thread, end_ordinal_exclusive: 9, end_byte_offset: bytes } });

  test("has its words if they were copied", async (t) => {
    const one = new Codex({ legacy: true, meta: { forked_from_id: OTHER_ID } });
    one.add("session_meta", { id: OTHER_ID, base_instructions: { text: LEAK } });
    one.turn("Hello", "Hello yourself.");
    one.turn("Go on", "Gladly.");
    const handoff = await readBack(t, one);
    assert.deepEqual([words(handoff).length, cover(handoff)], [4, FULL]);
  });

  test("names it if they were not, and does not open it", async (t) => {
    const place = await installed(t);
    const first = new Codex({ meta: { id: OTHER_ID } });
    first.turn("Hello", "Hello yourself.");
    place.put(codexPath(OTHER_ID), first.text());
    const fork = new Codex({ meta: { forked_from_id: OTHER_ID, ...base(OTHER_ID, first.text().length) } });
    fork.turn("Go on", "Gladly.");
    place.put(codexPath(), fork.text());
    const { handoff } = await place.ask({ target: "cli:codex", native_id: ID });
    assert.deepEqual(words(handoff), ["user: Go on", "assistant: Gladly."]);
    assert.deepEqual(cover(handoff), ["partial", `it goes on from the conversation ${OTHER_ID}, and what was said there is not in it`]);
  });

  test("a thread that was edited begins in its earlier files", async (t) => {
    const place = await installed(t);
    const first = new Codex();
    first.turn("one", "1");
    const kept = first.text().length;
    first.turn("wrong", "2");
    const second = new Codex({ meta: base(ID, kept) });
    second.turn("two", "2");
    const until = second.text().length;
    second.turn("wrong again", "3");
    const third = new Codex({ meta: base(ROLLOUTS[0], until) });
    third.turn("three", "3");
    place.put(codexPath(), first.text());
    place.put(codexPath(ID, "2026-12-24T01-02-04", `_${ROLLOUTS[0]}`), second.text());
    const newest = place.put(codexPath(ID, "2026-12-24T01-02-04", `_${ROLLOUTS[1]}`), third.text());
    const { handoff } = await place.ask({ target: "cli:codex", native_id: ID });
    assert.deepEqual(words(handoff), ["user: one", "assistant: 1", "user: two", "assistant: 2", "user: three", "assistant: 3"]);
    assert.deepEqual([cover(handoff), handoff.source["path"]], [FULL, newest]);
  });

  test("an earlier file that is gone, too short, or itself is missed", async (t) => {
    const missing = `it goes on from the conversation ${ROLLOUTS[0]}, and what was said there is not in it`;
    for (const [meta, why] of [
      [base(ROLLOUTS[0], 100), missing],
      [base(ID, 100), `it goes on from the conversation ${ID}, and what was said there is not in it`],
      [{ history_base: { thread_id: `words of ${LEAK}` } }, "it goes on from another conversation, and what was said there is not in it"],
    ] as const) {
      const one = new Codex({ meta });
      one.turn("Go on", "Gladly.");
      const handoff = await readBack(t, one);
      assert.deepEqual([words(handoff), cover(handoff)], [["user: Go on", "assistant: Gladly."], ["partial", why]]);
    }
    const place = await installed(t);
    const first = new Codex();
    first.turn("one", "1");
    place.put(codexPath(), first.text());
    const second = new Codex({ meta: base(ID, first.text().length + 1) });
    second.turn("two", "2");
    place.put(codexPath(ID, "2026-12-24T01-02-04", `_${ROLLOUTS[0]}`), second.text());
    const { handoff } = await place.ask({ target: "cli:codex", native_id: ID });
    assert.deepEqual(cover(handoff), ["partial", `it goes on from the conversation ${ID}, and what was said there is not in it`]);
  });
});

test("files that name each other have an end", async (t) => {
  const place = await installed(t);
  const names = [["04", ROLLOUTS[1]], ["03", ROLLOUTS[0]], ["03", ROLLOUTS[1]]] as const;
  for (const [index, [second, before]] of names.entries()) {
    const one = new Codex({ meta: { history_base: { thread_id: before, end_byte_offset: 10 } } });
    one.turn(`part ${index}`, "ok");
    const own = index === 0 ? "" : `_${ROLLOUTS[index === 1 ? 1 : 0]}`;
    place.put(codexPath(ID, `2026-12-24T01-02-${second}`, own), one.text());
  }
  const { status, handoff } = await place.ask({ target: "cli:codex", native_id: ID });
  assert.deepEqual([status, handoff.coverage, handoff.turns.length], [200, "partial", 2]);
});

describe("the file of a thread", () => {
  test("may be in any folder of sessions or archived_sessions, and the newest one counts", async (t) => {
    const place = await installed(t);
    const said = async (): Promise<string[]> => words((await place.ask({ target: "cli:codex", native_id: ID.toUpperCase() })).handoff);
    const file = (text: string): string => {
      const one = new Codex();
      one.turn(text, "ok");
      return one.text();
    };
    place.put(codexPath(OTHER_ID), "somebody else's");
    place.put(`.codex/sessions/rollout-x-${ID}.jsonl`, "another name");
    place.put(`.codex/archived_sessions/rollout-2026-12-24T01-02-03-${ID}.jsonl`, file("archived"));
    assert.deepEqual(await said(), ["user: archived", "assistant: ok"]);
    place.put(codexPath(ID, "2026-12-24T01-02-03", `_${ROLLOUTS[0]}`), file("edited"));
    assert.deepEqual(await said(), ["user: edited", "assistant: ok"]);
    place.put(codexPath(ID, "2026-12-24T01-02-03", `_${ROLLOUTS[1]}`), file("edited twice"));
    assert.deepEqual(await said(), ["user: edited twice", "assistant: ok"]);
    place.put(`.codex/sessions/2025/01/01/rollout-2027-01-01T00-00-00-${ID}.jsonl`, file("newest"));
    assert.deepEqual(await said(), ["user: newest", "assistant: ok"]);
  });

  test("that is a link is not followed", async (t) => {
    const place = await installed(t);
    const file = place.put(codexPath(OTHER_ID), "somebody else's");
    symlinkSync(file, join(place.home, codexPath()));
    const { status, body } = await place.ask({ target: "cli:codex", native_id: ID });
    assert.deepEqual([status, body], [502, { error: "conversation cannot be read: its file is a link" }]);
  });

  test("that is packed cannot be read yet", async (t) => {
    const place = await installed(t);
    place.put(`${codexPath()}.zst`, "x");
    const { status, body } = await place.ask({ target: "cli:codex", native_id: ID });
    assert.deepEqual([status, body], [502, { error: "conversation cannot be read: its file is packed (.zst)" }]);
  });
});

describe("what cannot be told", () => {
  test("a version that does not say what the user has written", async (t) => {
    const one = new Codex();
    one.message("user", `<environment_context>${LEAK}</environment_context>`);
    one.message("user", "Hello");
    one.message("assistant", "Hello yourself.");
    const handoff = await readBack(t, one);
    assert.deepEqual(words(handoff), ["assistant: Hello yourself."]);
    assert.deepEqual(cover(handoff), ["partial", "nothing in its file says which words are from the user"]);
  });

  test("words of the assistant that are only in an event", async (t) => {
    const why = "1 message of the assistant is not where its words are kept";
    for (const legacy of [true, false]) {
      const one = new Codex({ legacy });
      one.user("Hello");
      one.shows("Hello yourself.", "a1");
      one.says("Really.");
      assert.deepEqual(cover(await readBack(t, one)), ["partial", why]);
      const other = new Codex({ legacy }); // Another one that is only an item does not make up for it.
      other.user("Hello");
      other.message("assistant", "Hello yourself.");
      other.shows("Really.", "a2");
      assert.deepEqual(cover(await readBack(t, other)), ["partial", why]);
      other.message("assistant", "Really.");
      assert.deepEqual(cover(await readBack(t, other)), FULL);
    }
  });

  test("an event may have less than the item, and its id", async (t) => {
    const one = new Codex();
    one.user("Hello");
    one.message("assistant", "First.\nSecond.<memory>for itself</memory>\nThird.");
    one.shows("First.\n\nThird.");
    one.message("assistant", "<plan>\nAll of it\n</plan>", { id: "a1" });
    one.shows("as it was shown", "a1");
    assert.deepEqual(cover(await readBack(t, one)), FULL);
  });

  test("words of the user that are only an item", async (t) => {
    const one = new Codex();
    one.turn("Hello", "Hello yourself.");
    one.message("user", "<user_shell_command>ls</user_shell_command>");
    one.message("user", "# AGENTS.md instructions for /x");
    one.message("user", "And now?");
    one.turn("Bye", "Bye.");
    const handoff = await readBack(t, one);
    assert.deepEqual(cover(handoff), ["partial", "1 message in the name of the user is not where his words are kept"]);
  });

  test("words that a known line keeps in another form", async (t) => {
    const lost = "WORDS";
    const user = { type: "UserMessage" };
    for (const [kind, type, payload] of [
      ["response_item", "response_item", lost],
      ["event_msg", "event_msg", [lost]],
      ["message/assistant", "response_item", { type: "message", role: "assistant" }],
      ["message/assistant", "response_item", { type: "message", role: "assistant", content: [lost] }],
      ["message/assistant", "response_item", { type: "message", role: "assistant", content: { text: lost } }],
      ["assistant/output_text", "response_item", { type: "message", role: "assistant", content: [{ type: "output_text", text: [lost] }] }],
      ["response_item/reasoning", "response_item", { type: "reasoning", summary: [lost] }],
      ["reasoning/summary_text", "response_item", { type: "reasoning", summary: [{ type: "summary_text", text: { x: lost } }] }],
      ["event_msg/user_message", "event_msg", { type: "user_message", message: [{ type: "text", text: lost }] }],
      ["event_msg/user_message", "event_msg", { type: "user_message", text: lost }],
      ["user_message/shell", "event_msg", { type: "user_message", message: lost, kind: "shell" }],
      ["event_msg/agent_message", "event_msg", { type: "agent_message", message: { text: lost } }],
      ["event_msg/item_completed", "event_msg", { type: "item_completed", item: lost }],
      ["item_completed/UserMessage", "event_msg", { type: "item_completed", item: { ...user, text: lost } }],
      ["item_completed/UserMessage", "event_msg", { type: "item_completed", item: { ...user, content: { text: lost } } }],
      ["user/text", "event_msg", { type: "item_completed", item: { ...user, content: [{ type: "text", text: [lost] }] } }],
      ["item_completed/AgentMessage", "event_msg", { type: "item_completed", item: { type: "AgentMessage", text: lost } }],
    ] as const) {
      const one = new Codex();
      one.turn("Hello", "Hello yourself.");
      one.add(type, payload as object);
      const why = `1 entry of an unknown kind is left out (${kind})`;
      assert.deepEqual(cover(await readBack(t, one)), ["partial", why], JSON.stringify(payload));
    }
    const plain = new Codex(); // Whatever stands around it, this is a text.
    plain.user("Hello");
    plain.item("message", { role: "assistant", content: "Hello yourself." });
    const handoff = await readBack(t, plain);
    assert.deepEqual([words(handoff), cover(handoff)], [["user: Hello", "assistant: Hello yourself."], FULL]);
  });

  test("calls and results of tools in a form that is not known", async (t) => {
    const one = new Codex();
    one.user("Go");
    one.item("tool_search_call", { arguments: { query: "x" }, call_id: "c1" });
    one.item("tool_search_output", { tools: [{ type: "function", name: "read", description: "Reads a file" }, { name: 5 }], call_id: "c1" });
    one.item("web_search_call", { status: "completed" });
    one.item("image_generation_call", { status: "completed", revised_prompt: "a small cat", result: LEAK });
    one.item("function_call_output", { call_id: "c2", output: [{ type: "input_audio", audio_url: LEAK }, { type: "encrypted_content", encrypted_content: LEAK }] });
    const handoff = await readBack(t, one);
    assert.deepEqual(handoff.turns[1]?.parts, [
      { type: "tool_call", call_id: "c1", name: "tool_search_call", input: '{"query": "x"}' },
      { type: "tool_result", call_id: "c1", text: "read" },
      { type: "tool_call", name: "web_search_call", input: "null" },
      { type: "tool_call", name: "image_generation_call", input: "a small cat" },
      { type: "image" },
      { type: "tool_result", call_id: "c2", text: "" },
      { type: "audio" },
    ]);
    assert.deepEqual(cover(handoff), FULL);
    one.item("function_call_output", { call_id: "c3", output: { content: "words in an object" } });
    one.item("function_call_output", { call_id: "c4", output: [{ type: "input_file", filename: "a b", content: "words" }] });
    one.item("custom_tool_call_output", { call_id: "c5", result: "two words" });
    one.item("dance_call", { steps: "two words" });
    const kinds = "response_item/function_call_output, function_call_output/input_file, response_item/custom_tool_call_output, response_item/dance_call";
    assert.deepEqual(cover(await readBack(t, one)), ["partial", `4 entries of unknown kinds are left out (${kinds})`]);
  });

  test("a line that is too long, or cannot be read", async (t) => {
    const one = new Codex();
    one.turn("Hello", "Hello yourself.");
    one.message("assistant", "x".repeat(33_000_000));
    assert.deepEqual(cover(await readBack(t, one)), ["partial", "1 line of its file is longer than 32 MB"]);
  });

  test("unknown kinds count if they may have words", async (t) => {
    const one = new Codex();
    one.turn("Hello", "Hello yourself.");
    one.add("pulse", { count: 5 });
    one.add("aside", { text: "hm" });
    one.item("poem", { lines: ["roses are red"] });
    one.item("message", { role: "oracle", content: [{ type: "input_text", text: "words" }] });
    one.item("message", { role: "assistant", content: [{ type: "song", text: "words" }] });
    one.event("letter", { message: "words" });
    one.event("beat", { count: 5 });
    one.completed("Poem", { text: "words" });
    one.lines.push('{"type": "event_', '"x"');
    const { reason } = await readBack(t, one);
    const kinds = "aside, response_item/poem, message/oracle, assistant/song, event_msg/letter, item_completed/Poem";
    assert.equal(reason, `6 entries of unknown kinds are left out (${kinds}); 2 lines of its file cannot be read`);
  });

  test("pictures and other files stay where they are", async (t) => {
    const one = new Codex();
    one.user("Look", { content: [{ type: "text", text: "Look" }, { type: "image", image_url: LEAK }, { type: "local_image", path: LEAK }, { type: "text", text: "both" }] });
    const old = new Codex({ legacy: true });
    old.user("Look", { images: [LEAK], local_images: [`/${LEAK}`] });
    for (const [thread, text] of [[one, "Look\nboth"], [old, "Look"]] as const) {
      const handoff = await readBack(t, thread);
      const parts = [{ type: "text" }, { type: "image" }, { type: "image" }];
      assert.deepEqual(handoff.turns.map(({ text, parts }) => [text, parts]), [[text, parts]]);
      assert.deepEqual(cover(handoff), ["partial", "2 pictures or other files that the user has sent are left out"]);
    }
  });

  test("a picture in a form that is not known is one, too", async (t) => {
    const one = new Codex({ legacy: true });
    one.user("Look", { images: { url: LEAK }, local_images: null });
    assert.deepEqual(cover(await readBack(t, one)), ["partial", "1 picture or other file that the user has sent is left out"]);
  });

  test("other things that he may send are named by their kind only", async (t) => {
    const one = new Codex();
    one.user("Use it", { content: [{ type: "text", text: "Use it" }, { type: "skill", name: "x", path: LEAK }, { type: "mention", name: "y", path: LEAK }] });
    assert.deepEqual(cover(await readBack(t, one)), FULL);
    one.completed("UserMessage", { content: [{ type: "scent", text: "roses" }] });
    assert.deepEqual(cover(await readBack(t, one)), ["partial", "1 entry of an unknown kind is left out (user/scent)"]);
  });

  test("odd values are no reason to fail", async (t) => {
    const one = new Codex({ meta: { id: 5, history_base: 5 } });
    one.turn("Hello", "Hello yourself.");
    const odd = [null, 5, "", "x", [], {}, [null], [5], [[]], [{}], [{ type: 5 }], [{ type: "input_text" }], [{ type: "text", text: 5 }]];
    for (const value of odd) {
      one.lines.push({ type: "event_msg", payload: value }, { type: value, payload: value }, { payload: value });
      for (const role of ["user", "assistant"]) one.item("message", { role, content: value });
      for (const type of ["reasoning", "function_call", "function_call_output", "custom_tool_call", "web_search_call", "local_shell_call"]) {
        one.item(type, { summary: value, content: value, name: value, arguments: value, input: value, output: value, action: value, call_id: value });
      }
      for (const type of ["user_message", "agent_message", "item_completed"]) {
        one.event(type, { message: value, item: value, images: value, local_images: value, kind: value });
      }
      one.completed("UserMessage", { content: value });
    }
    one.turn("Still there?", "Yes.");
    const handoff = await readBack(t, one);
    assert.deepEqual(words(handoff).slice(-2), ["user: Still there?", "assistant: Yes."]);
  });
});
