import assert from "node:assert/strict";
import { test } from "node:test";

import { saidIn } from "../src/core/claude-words.ts";
import { ClaudeCode, FULL, LEAK, cover, readBack, words } from "./transcript-help.ts";

const SUMMARY = "This session is being continued from a previous conversation that ran out of context.";

test("a text is from the program only if nothing else is in it", async (t) => {
  // Whoever pastes a piece of a log or an old summary says something, too.
  const mine = [
    `${SUMMARY} Please check this text: is it right?`,
    "<command-name>/review</command-name> is what my log shows. Why does it fail?",
    "<command-name>/one</command-name>\n<command-name>/two</command-name>",
    "<command-name>/review</command-name>\n<command-args>a</command-args> b</command-args>",
    "<command-message>no name</command-message>",
    "<command-name>/review</command-name><bash-input>ls</bash-input>",
    "<bash-input>ls</bash-input><bash-stdout>x</bash-stdout>",
    "<bash-input>ls</bash-input> What does this tag mean?",
    "<bash-stdout>x</bash-stdout><bash-stderr></bash-stderr> What does this tag mean?",
    "<bash-stdout>x</bash-stdout> and <bash-stderr></bash-stderr>",
    "What is <ide_selection>a</ide_selection>",
    "<ide_selection>a</ide_selection> What is that?",
    "<ide_selection>a",
    "<p>one</p>",
  ];
  const one = new ClaudeCode();
  one.user("Hello");
  mine.forEach((text) => one.user(text));
  const handoff = await readBack(t, one);
  assert.deepEqual([words(handoff), cover(handoff)], [["Hello", ...mine].map((text) => `user: ${text}`), FULL]);
});

test("words between two notes of the program may be from either", async (t) => {
  const one = new ClaudeCode();
  one.user("Hello");
  one.user("<ide_selection>a</ide_selection> My real question <ide_selection>b</ide_selection>");
  one.user("<ide_selection>a</ide_selection>\n<ide_opened_file>b</ide_opened_file>\n");
  const handoff = await readBack(t, one);
  assert.deepEqual([words(handoff), cover(handoff)], [["user: Hello"], ["partial", "1 entry of an unknown kind is left out (user/text)"]]);
});

test("a reminder before words is left out, and missed: he may have pasted it", async (t) => {
  const reminder = `<system-reminder>\n${LEAK}\n</system-reminder>`;
  const one = new ClaudeCode();
  one.user([{ type: "text", text: `${reminder}\n${reminder}` }, { type: "text", text: "Mine" }]);
  assert.deepEqual(cover(await readBack(t, one)), FULL);
  one.user(`${reminder}\n${reminder} Mine, too`);
  const handoff = await readBack(t, one);
  const why = "a <system-reminder> before words of the user is left out, and may be from him";
  assert.deepEqual([words(handoff), cover(handoff)], [["user: Mine", "user: Mine, too"], ["partial", why]]);
});

test("commands, and what they have said", () => {
  const command = "<command-message>review is running</command-message>\n<command-name>/review</command-name>";
  for (const [text, said] of [
    [`${command}\n<command-args>the <last> one</command-args>`, { kind: "words", text: "/review the <last> one" }],
    [`${command}\n<skill-format>true</skill-format>`, { kind: "words", text: "/review" }],
    ["<bash-input>cat <<X\n</bash-input>", { kind: "words", text: "! cat <<X\n" }],
    ["<bash-stdout>a</bash-stdout><bash-stderr>b</bash-stderr>", { kind: "output", text: "a\nb" }],
    ["<bash-stderr>b</bash-stderr>", { kind: "output", text: "b" }],
    ["<bash-stdout></bash-stdout><bash-stderr></bash-stderr>", { kind: "output", text: "" }],
    ['<task-notification id="1">x</task-notification>', { kind: "nothing" }],
    [" \n", { kind: "nothing" }],
  ] as const) {
    assert.deepEqual(saidIn(text), said, text);
  }
});

test("a long text does not take long", () => {
  const began = performance.now();
  for (const text of ["<ide_selection>".repeat(200_000), "<bash-stdout></bash-stdout>".repeat(100_000), "<command-name>a</command-name>".repeat(100_000)]) saidIn(text);
  assert.ok(performance.now() - began < 20_000); // A tenth of a second on most computers.
});
