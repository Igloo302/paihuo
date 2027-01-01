import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { writeSpeakers } from "./acp-help.ts";
import { talker, writeTargets } from "./cli-help.ts";
import { PYTHON, folder } from "./help.ts";
import { ROOT, httpVectors, served } from "./http-help.ts";
import { enable, writePlugin } from "./plugin-help.ts";

/** What tests/conformance finds right already. Each step makes these lists longer. */
const PASS = [
  "key-required", "key-wrong", "key-free", "error-object", "body-object", "body-limit", "body-chunked", "mcp-post",
  "mcp-notification", "mcp-array", "mcp-version", "mcp-initialize", "mcp-methods", "mcp-origin", "mcp-host", "mcp-errors",
  "tool-list", "tool-hints", "tool-arguments", "tool-result", "tool-refusal", "tool-parity", "session-lists",
  "targets-list", "targets-tier", "targets-inline", "targets-tool", "start-refusals", "start-unknown", "wait-refusals",
  "show-refusals", "sid-refusals", "health-fields", "health-counts", "control-gate", "control-events", "batch-refusals", "batch", "batch-tool", "batch-run",
  "batch-again", "batch-long", "wait-sids", "wait-island", "content-type",
];
/** With other machines too: this one itself, and one that is not there. */
const PASS_WITH_PEERS = ["targets-peers", "hop-lists", "hop-second", "peer-errors", "peer-gone", "wait-peers"];
/** With a target that gets some tasks, a command, an agent that stays or a plugin. */
const PASS_WITH_TARGET = [
  "start-fields", "start-folder", "start", "start-ignored", "wait-running", "send-running", "wait", "wait-run", "wait-timeout",
  "wait-tool", "show", "short-sid", "show-pages", "show-size", "show-parameters", "show-tool", "show-result", "result-line",
  "session-row", "send", "stop", "archive", "open", "start-tool", "stop-running", "end-tools", "a2a-card", "a2a-task", "a2a-old", "a2a-context", "a2a-errors", "wait-summary", "batch-taken", "batch-folder",
  "batch-start", "batch-queue", "batch-wait", "batch-timeout", "batch-slots",
];
/** A plugin may leave a field out that all others use, so these say nothing about one. And A2A clients cannot have it. */
const NOT_FOR_PLUGINS = ["start-folder", "start-ignored", "batch-folder", "a2a-card", "a2a-task", "a2a-old", "a2a-context", "a2a-errors"];
/** It takes a moment, has two lines with a conclusion and repeats its task: each of them lets a check see more. */
const COMMAND = talker("slow", 'sleep 3; echo "heard $3"; echo "RESULT: first"; echo "RESULT: $1 $3"');

const AGENT = 'open; n=1; while :; do sleep 3; t=${line#*\'"text": "\'}; t=${t%\'"}]}}\'}; say "heard $t\\nRESULT: first\\nRESULT: $n $t"; over; n=$((n+1)); hear; done';

interface Row {
  readonly check: string;
  readonly status: "ok" | "FAIL" | "skip";
  readonly got: string;
}

/** The names of the checks that found nothing wrong. All others have to say that something comes later. */
async function passed(t: TestContext, ...more: string[]): Promise<string[]> {
  const place = folder(t);
  writeSpeakers(place, { slow: AGENT }, httpVectors.a2a.acp as object[]);
  writeTargets(place, [COMMAND]);
  writePlugin(place, "slow", { script: AGENT, accepts: ["folder", "model"] });
  enable(place, "slow");
  const server = await served(t, { folder: place });
  // With a target, all of its sessions would be there twice.
  const peers = more.length > 0 ? [] : [{ name: "self", url: `http://127.0.0.1:${server.port}` }, { name: "off", url: "http://127.0.0.1:1" }];
  writeFileSync(join(place, "nodes.json"), JSON.stringify(peers.map((peer) => ({ ...peer, token_file: "api-key.txt" }))));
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
  const found = await passed(t);
  assert.deepEqual(found.filter((name) => !PASS_WITH_PEERS.includes(name)), PASS);
  assert.deepEqual(new Set(found), new Set([...PASS, ...PASS_WITH_PEERS]));
});

describe("SPEC.md: so are the tasks", { concurrency: true }, () => { // For ten seconds each, nearly all of which is a sleep.
  for (const target of ["cli:slow", "acp:slow", "slow:one"]) {
    test(`of ${target}`, async (t) => {
      const found = await passed(t, "--target", target, "--queue");
      const wanted = PASS_WITH_TARGET.filter((name) => target !== "slow:one" || !NOT_FOR_PLUGINS.includes(name));
      assert.deepEqual(found.filter((name) => !PASS.includes(name)), wanted);
      assert.deepEqual(found.filter((name) => PASS.includes(name)), PASS);
    });
  }
});
