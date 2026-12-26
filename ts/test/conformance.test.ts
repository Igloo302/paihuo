import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { talker, writeTargets } from "./cli-help.ts";
import { PYTHON, folder } from "./help.ts";
import { ROOT, httpVectors, served } from "./http-help.ts";

/** What tests/conformance finds right already. Each step makes these lists longer. */
const PASS = [
  "key-required", "key-wrong", "key-free", "error-object", "body-object", "body-limit", "body-chunked", "mcp-post",
  "mcp-notification", "mcp-array", "mcp-version", "mcp-initialize", "mcp-methods", "mcp-origin", "mcp-host", "mcp-errors",
  "tool-list", "tool-hints", "tool-arguments", "tool-result", "tool-refusal", "tool-parity", "session-lists",
  "targets-list", "targets-tier", "targets-inline", "targets-tool", "start-refusals", "start-unknown", "wait-refusals",
  "show-refusals", "sid-refusals", "health-fields", "health-counts", "wait-sids", "wait-island", "content-type",
];
/** With a target that gets some tasks: all that needs neither A2A nor a batch of several tasks. */
const PASS_WITH_TARGET = [
  "start-fields", "start-folder", "start", "start-ignored", "wait-running", "send-running", "wait", "wait-run", "wait-timeout",
  "wait-tool", "show", "short-sid", "show-pages", "show-size", "show-parameters", "show-tool", "show-result", "result-line",
  "session-row", "send", "stop", "archive", "start-tool", "stop-running", "end-tools", "wait-summary", "batch-taken", "batch-folder",
];
/** It takes a moment, has two lines with a conclusion and repeats its task: each of them lets a check see more. */
const SLOW = talker("slow", 'sleep 2; echo "heard $3"; echo "RESULT: first"; echo "RESULT: $1 $3"');

interface Row {
  readonly check: string;
  readonly status: "ok" | "FAIL" | "skip";
  readonly got: string;
}

/** The names of the checks that found nothing wrong. All others have to say that something comes later. */
async function passed(t: TestContext, ...more: string[]): Promise<string[]> {
  const place = folder(t);
  writeFileSync(join(place, "acp-targets.json"), JSON.stringify(httpVectors.a2a.acp));
  writeTargets(place, [SLOW]);
  const server = await served(t, { folder: place });
  const args = [`http://127.0.0.1:${server.port}`, "--key-file", join(place, "api-key.txt"), "--json", ...more];
  // Not spawnSync(): somebody has to read what the server says meanwhile.
  const child = spawn(PYTHON, [join(ROOT, "tests/conformance"), ...args], { stdio: ["ignore", "pipe", "inherit"] });
  let said = "";
  child.stdout.setEncoding("utf8").on("data", (piece: string) => (said += piece));
  await new Promise((resolve) => child.on("close", resolve));
  const { checks } = JSON.parse(said) as { checks: readonly Row[] };
  const later = "is not in the TypeScript version of paihuo yet";
  assert.deepEqual(checks.filter(({ status, got }) => status === "FAIL" && !got.includes(later)), []);
  return checks.filter(({ status }) => status === "ok").map(({ check }) => check);
}

test("SPEC.md: what this version has is right, and all else says that it comes later", async (t) => {
  assert.deepEqual(await passed(t), PASS);
});

test("SPEC.md: so are the tasks of a cli: target", async (t) => {
  const found = await passed(t, "--target", "cli:slow");
  assert.deepEqual(found.filter((name) => !PASS.includes(name)), PASS_WITH_TARGET);
  assert.deepEqual(found.filter((name) => PASS.includes(name)), PASS);
});
