import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

import { PYTHON, folder } from "./help.ts";
import { ROOT, httpVectors, served } from "./http-help.ts";

/** What tests/conformance finds right already. Each step makes this list longer. */
const PASS = [
  "key-required", "key-wrong", "key-free", "error-object", "body-object", "mcp-methods", "targets-list", "targets-tier",
  "targets-inline", "show-refusals", "health-fields", "health-counts", "content-type",
];

interface Row {
  readonly check: string;
  readonly status: "ok" | "FAIL" | "skip";
  readonly got: string;
}

test("SPEC.md: what this step has is right, and all else says that it comes later", async (t) => {
  const place = folder(t);
  writeFileSync(join(place, "acp-targets.json"), JSON.stringify(httpVectors.a2a.acp));
  writeFileSync(join(place, "cli-targets.json"), JSON.stringify(httpVectors.a2a.cli));
  const server = await served(t, { folder: place });
  const address = `http://127.0.0.1:${server.port}`;
  const args = [address, "--key-file", join(place, "api-key.txt"), "--json"];
  // Not spawnSync(): somebody has to read what the server says meanwhile.
  const child = spawn(PYTHON, [join(ROOT, "tests/conformance"), ...args], { stdio: ["ignore", "pipe", "inherit"] });
  let said = "";
  child.stdout.setEncoding("utf8").on("data", (piece: string) => (said += piece));
  await new Promise((resolve) => child.on("close", resolve));
  const { checks } = JSON.parse(said) as { checks: readonly Row[] };
  assert.deepEqual(checks.filter(({ status }) => status === "ok").map(({ check }) => check), PASS);
  const later = "is not in the TypeScript version of paihuo yet";
  assert.deepEqual(checks.filter(({ status, got }) => status === "FAIL" && !got.includes(later)), []);
});
