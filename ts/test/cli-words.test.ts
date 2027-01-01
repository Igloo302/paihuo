import assert from "node:assert/strict";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { argumentsOf, outcomeOf, sessionIdIn, withReport } from "../src/core/cli-words.ts";
import { extractOf, firstFieldWords, jsonFieldWords } from "../src/core/conclusion.ts";
import { Targets } from "../src/core/targets.ts";
import type { CliTarget } from "../src/core/targets.ts";
import { firstCharacters, logText } from "../src/os/text.ts";
import { cliVectors, plain, writeTargets } from "./cli-help.ts";
import type { Target } from "./cli-help.ts";
import { coreVectors } from "./core-help.ts";
import { folder, joined } from "./help.ts";
import type { Parts } from "./help.ts";

/** The targets of some entries, in their order. */
async function targetsOf(t: TestContext, configs: readonly Target[]): Promise<CliTarget[]> {
  const place = folder(t);
  writeTargets(place, configs);
  const found = await new Targets(place, place, assert.fail).cli();
  assert.equal(found.length, configs.length);
  return found;
}

const textOf = (said: string | Parts): string => (typeof said === "string" ? said : joined(said));

describe("what a command is told", () => {
  test("is what paihuo.py tells it, whatever the prompt looks like", async (t) => {
    const targets = await targetsOf(t, cliVectors.commands.map(({ config }) => config));
    for (const [n, { later, session, args }] of cliVectors.commands.entries()) {
      const target = targets[n];
      assert.ok(target);
      for (const [index, prompt] of cliVectors.prompts.entries()) {
        const found = argumentsOf(target, later ? "later" : "first", session, prompt);
        assert.deepEqual(found, args[index], JSON.stringify([cliVectors.commands[n]?.config, prompt]));
      }
    }
  });

  test("with a report, it is asked for its conclusion", () => {
    for (const [text, asked] of cliVectors.suffixes) assert.equal(withReport(text), asked, JSON.stringify(text));
  });
});

test("what a command has said and how it has ended give the outcome of paihuo.py", async (t) => {
  const targets = await targetsOf(t, cliVectors.outcomes.map(({ config }) => ({ ...config, timeout: 7 })));
  for (const [n, { out, err, ends }] of cliVectors.outcomes.entries()) {
    const target = targets[n];
    assert.ok(target);
    const [output, errors] = [logText(Buffer.from(textOf(out))), textOf(err)];
    for (const { stopped, late, code, fields } of ends) {
      const end = { stopped, isLate: late, exit: code };
      const found = await outcomeOf(target, end, { start: output, end: output }, { start: errors, end: errors });
      assert.deepEqual(plain(new Map(Object.entries(found))), JSON.parse(fields), JSON.stringify([out, err, end]).slice(0, 500));
      assert.deepEqual(Object.keys(found), Object.keys(JSON.parse(fields) as object)); // For the same registry.json.
    }
  }
});

test("of a long output the start gives the preview, and the end gives the conclusion", async (t) => {
  const extract = "json-field:text";
  const [plainOne, talks] = await targetsOf(t, [
    { name: "a", cmd: "x", extract: "last-line" },
    { name: "b", cmd: "x", args: ["{session}"], new: ["{id}"], resume: ["{id}"], extract },
  ]);
  assert.ok(plainOne && talks);
  const said = (start: string, end: string) => ({ start, end });
  const nothing = said("", "");
  const end = { stopped: null, isLate: false, exit: 0 };
  assert.deepEqual(await outcomeOf(plainOne, end, said("one\ntw", "last\n"), nothing), { activity: "done", result: "last", preview: "one\ntw" });
  const lines = said('{"text": "one"}\n{"te', '{"text": "last"}\n{"usage": 1}\n');
  assert.deepEqual(await outcomeOf(talks, end, lines, nothing), { activity: "done", result: "last", preview: "one" });
  const failed = await outcomeOf(plainOne, { ...end, exit: 1 }, nothing, said("first", "RESULT: x\nlast"));
  assert.deepEqual(failed, { activity: "failed", result: "FAIL exit 1: last", preview: "first" });
});

test("the first words of a field are found without the others", async () => {
  const texts = [...cliVectors.outcomes.map(({ out }) => textOf(out)), ...coreVectors.fields.map(({ text }) => text)];
  const paths = new Set([...coreVectors.fields.map(({ path }) => path), "item.text", "out.0.text"]);
  let count = 0;
  for (const text of texts) {
    for (const path of paths) {
      const words = await jsonFieldWords(text, path);
      if (words !== "") count += 1;
      for (const most of [1, 5, 80]) assert.equal(await firstFieldWords(text, path, most), firstCharacters(words, most));
    }
  }
  assert.ok(count > 20, String(count));
  // Else a command with a hundred thousand lines would keep everybody waiting at its end.
  const lines = `${'{"a": "word"}\n'.repeat(1000)}${"[".repeat(400)}`;
  assert.equal(await firstFieldWords(lines, "a", 9), "word\nword");
});

test("the id of a conversation is the first one that can be an argument", async () => {
  for (const { text, path, id } of cliVectors.ids) assert.equal(await sessionIdIn(text, path), id, JSON.stringify([text, path]));
  assert.deepEqual(extractOf("json-field:id"), { kind: "json-field", path: "id" });
});
