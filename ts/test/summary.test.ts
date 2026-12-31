import assert from "node:assert/strict";
import { test } from "node:test";

import { conclusionIn, countsOf, statusOf, summaryOf } from "../src/core/summary.ts";
import type { WaitRow } from "../src/core/summary.ts";
import { parseJson } from "../src/os/json.ts";
import { coreVectors, entryOf, value } from "./core-help.ts";
import { like } from "./help.ts";

test("the text about several sessions, and how many there are of each status", () => {
  for (const { rows: given, counts, text } of coreVectors.summaries) {
    const rows: WaitRow[] = [];
    for (const row of given) {
      const last = rows.at(-1) ?? {};
      if (typeof row === "number") rows.push(...Array.from({ length: row }, () => last));
      else rows.push(Object.fromEntries(entryOf(row)));
    }
    assert.deepEqual(countsOf(rows), counts);
    assert.deepEqual(like(text, summaryOf(rows)), text, JSON.stringify(given).slice(0, 300));
  }
});

test("the status of a row", () => {
  for (const [activity, result, error, status] of coreVectors.statuses) {
    assert.equal(statusOf(value(activity), result, error), status, JSON.stringify([activity, result, error]));
  }
});

test("a conclusion in a row is one line, whatever an odd entry has", () => {
  for (const { json, line } of coreVectors.results) assert.equal(conclusionIn(parseJson(json)), line, json.slice(0, 80));
});
