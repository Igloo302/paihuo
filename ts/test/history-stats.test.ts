import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { historyQuestion } from "../src/core/history-stats.ts";
import { statusOf } from "../src/core/summary.ts";

describe("history and stats questions", () => {
  test("history limits are capped and validated", () => {
    const ok = historyQuestion((name) => (name === "limit" ? "200" : ""));
    assert.equal(ok && "limit" in ok ? ok.limit : -1, 100);
    const bad = historyQuestion((name) => (name === "limit" ? "0" : ""));
    assert.equal(bad && "status" in bad ? bad.status : 0, 400);
  });

  test("status matches wait rows", () => {
    assert.equal(statusOf("done", "fine", ""), "ok");
    assert.equal(statusOf("failed", "x", ""), "failed");
  });
});