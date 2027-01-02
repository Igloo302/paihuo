import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { frozen } from "../src/core/frozen.ts";
import { isWaitOver, needsSomething } from "../src/core/session.ts";
import { isRowOver, isTurnOver, summaryOf } from "../src/core/summary.ts";
import { normalizeReason, waitingFields, WaitingTracker } from "../src/core/waiting-approval.ts";
import { isJsonObject, pythonJsonIn } from "../src/os/json.ts";

describe("waiting for a person (9.1)", () => {
  test("normalizes reason and builds store fields", () => {
    const shown = waitingFields({ reason: normalizeReason("login_required"), message: "Sign in" });
    assert.equal(shown["activity"], "waiting_approval");
    assert.equal(shown["attention"], "approval-required");
    const waiting = shown["waiting"];
    assert.ok(isJsonObject(waiting));
    assert.equal(waiting.get("reason"), "login_required");
    assert.equal(waiting.get("message"), "Sign in");
    assert.equal(normalizeReason("weird"), "other");
  });

  test("tracks tool_call waiting until the tool completes", () => {
    const tracker = new WaitingTracker();
    const call = pythonJsonIn(
      '{"sessionUpdate":"tool_call","toolCallId":"t","_meta":{"paihuo":{"waiting":{"reason":"captcha","message":"Solve it"}}}}',
      20,
    );
    const over = pythonJsonIn('{"sessionUpdate":"tool_call_update","toolCallId":"t","status":"completed"}', 20);
    if (!isJsonObject(call) || !isJsonObject(over)) throw new Error("bad test object");
    assert.notEqual(tracker.hear(call, true), null);
    assert.equal(tracker.hear(call, true), null);
    assert.notEqual(tracker.hear(over, true), null);
    assert.equal(tracker.hear(over, true), null);
  });

  test("does not end a default wait, but ends wait with attention", () => {
    assert.equal(isTurnOver("waiting_approval"), false);
    assert.equal(isWaitOver("waiting_approval", "approval-required", false), false);
    assert.equal(isWaitOver("processing", "permission", true), true);
    assert.equal(isRowOver({ activity: "waiting_approval", attention: "approval-required" }, false), false);
    assert.equal(isRowOver({ activity: "processing", attention: "question" }, true), true);
  });

  test("summary names approval-required with the message", () => {
    const text = summaryOf([{
      id: "t1",
      sid: "acp-1",
      target: "stub:x",
      status: "running",
      activity: "waiting_approval",
      attention: "approval-required",
      waiting: frozen(new Map([["reason", "other"], ["message", "Open the app"]])),
      result: "",
    }]);
    assert.match(text, /approval-required: Open the app/);
    assert.ok(needsSomething("approval-required"));
  });
});