import assert from "node:assert/strict";
import { test } from "node:test";

import { withReport } from "../src/core/cli-words.ts";
import { SIDS_MAX, WAIT_MAX_SEC } from "../src/core/core.ts";
import type { WaitQuestion } from "../src/core/core.ts";
import { sendQuestion, waitInArguments, waitInQuery } from "../src/ingress/questions.ts";
import type { Fields } from "../src/ingress/questions.ts";
import { batchQuestion, startQuestion } from "../src/ingress/start.ts";
import { WrongValue, flagIn, isYes, wholeNumber } from "../src/ingress/values.ts";
import { parseJson, wellFormed } from "../src/os/json.ts";
import type { JsonObject } from "../src/os/json.ts";
import { cliVectors } from "./cli-help.ts";
import { httpVectors } from "./http-help.ts";

type Asked = (typeof httpVectors.waits)[number]["asked"];

/** What it gives, or the words with which it refuses. */
function outcome<T>(call: () => T): { readonly given: T | null; readonly error: string | null } {
  try {
    return { given: call(), error: null };
  } catch (error) {
    if (!(error instanceof WrongValue)) throw error;
    return { given: null, error: error.message };
  }
}

/** The question as paihuo.py takes it. For a run that is no batch it only looks for a true `summary`. */
function likePython(question: WaitQuestion | null): Asked {
  if (question === null) return null;
  if ("sid" in question) return { ...question, summary: null };
  return "run" in question ? { ...question, summary: question.summary || null } : question;
}

test("what a /wait asks for", () => {
  for (const { query, asked, error } of httpVectors.waits) {
    const found = outcome(() => waitInQuery(query));
    assert.deepEqual([likePython(found.given), found.error], [asked, error], query.slice(0, 200));
  }
});

test("what the tool `wait` asks for", () => {
  for (const { json, asked, error } of httpVectors.wait_tools) {
    const given = (parseJson(json) ?? new Map()) as JsonObject;
    const found = outcome(() => waitInArguments(given));
    if (json.includes("ud83d")) continue; // Texts are repaired before that, see mcp.test.ts.
    assert.deepEqual([likePython(found.given), found.error], [asked, error], json.slice(0, 200));
  }
});

/** The fields of a body, as a route gets them. */
function fieldsOf(json: string): Fields {
  const body = wellFormed(parseJson(json)) as JsonObject;
  return (name) => body.get(name);
}

test("what a /start asks for", () => {
  for (const { json, asked, error } of cliVectors.starts) {
    const { given, error: refused } = outcome(() => startQuestion(fieldsOf(json)));
    assert.deepEqual([given === null, refused], [asked === null, error], json);
    if (given === null) continue;
    const { target, text, report, run, folder, model, effort } = given;
    const ignored = [model === null ? [] : ["model"], effort === null ? [] : ["effort"]].flat();
    const words = report ? withReport(text) : text;
    const found = { name: target.slice(4), text: words, run, folder, ignored: ignored.length > 0 ? ignored : null };
    assert.deepEqual([target.slice(0, 4), found], ["cli:", asked], json);
  }
});

test("what a batch of one task asks for", () => {
  let later = 0;
  for (const { json, asked, error } of cliVectors.batches) {
    const { given, error: refused } = outcome(() => batchQuestion(fieldsOf(json), 120));
    assert.equal(refused, error, json);
    if (given === null || asked === null) continue;
    const { limit, ...others } = asked;
    if (typeof given === "string") {
      later += 1;
      assert.deepEqual([given, limit === null], ["a timeout for a task", false], json);
      continue;
    }
    const { id, task, timeout, most } = given;
    assert.deepEqual({ id, ...task, timeout, most }, { ...others, report: others.report ?? false }, json);
  }
  assert.equal(later, 4);
});

test("what a /send asks for", () => {
  for (const { json, asked, error } of cliVectors.sends) {
    const { given, error: refused } = outcome(() => sendQuestion(fieldsOf(json)));
    const found = given === null ? null : [given.sid.trim(), given.text]; // The Core knows which spaces do not count.
    assert.deepEqual([found, refused], [asked, error], json);
  }
});

test("whether a run is told with its conclusions is known only later if nobody says it", () => {
  const [run, timeout] = ["r", 5];
  assert.deepEqual(waitInQuery("run=r&timeout=5"), { run, timeout, summary: null });
  assert.deepEqual(waitInQuery("run=r&timeout=5&summary=0"), { run, timeout, summary: false });
});

test("the limits are those of the Python version", () => {
  const { WAIT_MAX_SEC: most, FANOUT_MAX_TASKS } = httpVectors.limits;
  assert.deepEqual([WAIT_MAX_SEC, SIDS_MAX], [most, FANOUT_MAX_TASKS]);
});

test("the forms of a value", () => {
  assert.deepEqual([undefined, null, "", "7", " 7 ", 7, 10n ** 30n].map((value) => wholeNumber(value, "x", 1)), [
    null, null, null, 7, 7, 7, 1e30,
  ]);
  assert.equal(wholeNumber(70, "x", 1, 50), 50);
  assert.equal(outcome(() => wholeNumber(-(10n ** 30n), "x", 0)).error, "x must be >= 0");
  assert.equal(outcome(() => wholeNumber([], "x", 0)).error, "x must be an integer");
  assert.deepEqual([true, 1, "1", " Yes ", "TRUE"].map((value) => [flagIn(value, "x"), isYes(value)]), Array(5).fill([true, true]));
  assert.deepEqual([false, 0, "0", "no", " False "].map((value) => [flagIn(value, "x"), isYes(value)]), Array(5).fill([false, false]));
  for (const value of ["on", "", 2, null, []]) assert.equal(outcome(() => flagIn(value, "x")).error, "x must be a boolean");
  assert.ok(![undefined, null, "on", 2, [1]].some(isYes));
});
