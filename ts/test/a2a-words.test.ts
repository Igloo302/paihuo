import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { A2A_CODES, A2A_ENDS, A2A_STATES } from "../src/core/a2a-protocol.ts";
import { ID_MAX, answerIn, cardPlaces, chooseInterface, failLine, failureOf, holdsLines, isTask, stateIn, wordsOf } from "../src/core/a2a-words.ts";
import { RemoteError } from "../src/core/remote.ts";
import { isJsonObject, parsePythonJson } from "../src/os/json.ts";
import type { JsonObject } from "../src/os/json.ts";
import { isHttpUrl } from "../src/os/url.ts";
import { a2aVectors } from "./a2a-help.ts";
import { like, workedMs } from "./help.ts";

const { limits, words } = a2aVectors;

function objectIn(text: string): JsonObject {
  const found = parsePythonJson(text);
  assert.ok(isJsonObject(found), text);
  return found;
}

/** What is wrong, in words. */
function problemOf(work: () => unknown): string {
  try {
    work();
  } catch (error) {
    assert.ok(error instanceof RemoteError, String(error));
    return error.message.toWellFormed();
  }
  assert.fail("there is no problem");
}

test("the words and numbers of the protocol", () => {
  assert.deepEqual([A2A_STATES, A2A_ENDS, A2A_CODES], [words.states, words.ends, words.codes]);
  assert.equal(ID_MAX, limits.REMOTE_ID_MAX);
  assert.equal(failLine("x".repeat(1000)).length, limits.A2A_REASON_MAX);
  assert.equal(failLine(" a\n b"), "FAIL a b");
});

describe("the card of an agent", () => {
  test("where it is", () => {
    for (const { url, paths, said } of a2aVectors.places) {
      const { cards, shown } = cardPlaces(url);
      assert.deepEqual(cards.map(({ path }) => path), paths, url);
      for (const card of cards) assert.equal(isHttpUrl(card.url) && card.url.endsWith(card.path), true, card.url);
      assert.equal(`no Agent Card under ${shown} (HTTP 404)`, said);
    }
  });

  test("the best of its interfaces, or why there is none", () => {
    for (const { card, chosen, error } of a2aVectors.cards) {
      const found = objectIn(card);
      if (chosen === null) assert.equal(problemOf(() => chooseInterface(found, a2aVectors.card_url)), error, card);
      else {
        const { path, version, tenant } = chooseInterface(found, a2aVectors.card_url);
        const got = [like(chosen.path, path), like(chosen.version, version), like(chosen.tenant, tenant)];
        assert.deepEqual(got, [chosen.path, chosen.version, chosen.tenant], card);
      }
    }
  });
});

describe("an answer", () => {
  test("its state, its words, and why it is a failure", () => {
    for (const { result, error, task, state, note, output, text, failure } of a2aVectors.answers) {
      const given = parsePythonJson(result);
      if (error !== undefined) {
        assert.equal(problemOf(() => answerIn(given)), error, result);
        continue;
      }
      const answer = answerIn(given);
      const found = stateIn(answer);
      const said = wordsOf(answer, found);
      const clean = Object.fromEntries(Object.entries(said).map(([name, value]) => [name, value.toWellFormed()]));
      assert.deepEqual([isTask(answer), found, clean], [task, state, { note, output, text }], result);
      if (failure !== null) assert.equal(failureOf(found, said.note, said.output).toWellFormed(), failure, result);
    }
  });

  test("whether lines are in a text, also if both were made to take long", () => {
    // Looking for the second in the first would take minutes with String.includes().
    const many = "a".repeat(1_200_000);
    const began = workedMs();
    assert.equal(holdsLines(many.repeat(2), `${many}b${many}`), false);
    assert.equal(holdsLines(`${many}\nb\n${many}`, `b\n${many}`), true);
    assert.equal(holdsLines("a\n".repeat(1_200_000), `${"a\n".repeat(600_000)}b\n${"a\n".repeat(500_000)}`), false);
    assert.ok(workedMs() - began < 5000);
  });

  test("one with a million small things in it is read like any other", () => {
    const filled = (one: string, more = ""): string => `{"id": "t", "status": {"state": "completed"}, ${more}${Array(300_000).fill(one).join(",")}]}`;
    const parts = (one: string): string => `${filled(one, '"artifacts": [{"parts": [')}]}`;
    for (const [text, length] of [
      [parts('{"text": "a"}'), 599_999], [parts('{"text": " a"}'), 600_000], [parts('{"text": "a\\n"}'), 600_000], [parts('{"data": 1}'), 599_999], [parts("{}"), 0],
      [filled('{"parts": [{"text": "a"}]}', '"artifacts": ['), 899_998], [filled('{"role": "agent"}', '"history": ['), 0], [filled("{}", '"artifacts": ['), 0],
    ] as const) {
      const answer = answerIn(objectIn(text));
      const began = workedMs();
      assert.equal(wordsOf(answer, "completed").text.length, length, text.slice(0, 120));
      assert.ok(workedMs() - began < 2000, `${workedMs() - began} ms for ${text.slice(0, 120)}`);
    }
  });
});
