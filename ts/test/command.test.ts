import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { PYTHON, folder } from "./help.ts";
import { ROOT, served } from "./http-help.ts";

const OVER = { target: "cli:x", kind: "cli", at: "2026-12-24T01:02:03Z", activity: "done", result: "fine" };
const SHORT = ["one", "two", "RESULT: fine"];
const LONG = Array.from({ length: 400 }, (_, n) => `line ${n} ${"-".repeat(50)}`);

/** What `paihuo` says to a server with two finished sessions. */
async function command(t: TestContext, old: boolean) {
  const place = folder(t);
  const entry = { ...OVER, expired: true, settled: true };
  writeFileSync(join(place, "registry.json"), JSON.stringify({ sessions: { "cli-short": entry, "cli-long": entry } }));
  mkdirSync(join(place, "logs"));
  for (const [sid, lines] of [["cli-short", SHORT], ["cli-long", LONG]] as const) {
    writeFileSync(join(place, `logs/${sid}.md`), `${lines.join("\n")}\n`);
  }
  const { port } = await served(t, { folder: place, old });
  const env = { PATH: process.env["PATH"] ?? "", HOME: "/nonexistent/home", PAIHUO_HOME: place, PAIHUO_PORT: String(port) };
  return async (...words: string[]): Promise<readonly [string[], string]> => {
    // Not spawnSync(): somebody has to read what the server says meanwhile.
    const child = spawn(PYTHON, [join(ROOT, "paihuo_cli.py"), ...words], { env, stdio: ["ignore", "pipe", "pipe"] });
    let [out, err] = ["", ""];
    child.stdout.setEncoding("utf8").on("data", (piece: string) => (out += piece));
    child.stderr.setEncoding("utf8").on("data", (piece: string) => (err += piece));
    assert.equal(await new Promise((resolve) => child.on("close", resolve)), 0, err);
    return [out.trimEnd().split("\n"), err];
  };
}

test("the command of the Python version works with this one", async (t) => {
  const [theirs, ours] = await Promise.all([command(t, true), command(t, false)]);
  assert.deepEqual(await ours("show", "cli-short"), [SHORT, ""]);
  for (const words of [["targets"], ["sessions"], ["sessions", "--json"], ["show", "cli-short", "--json"]]) {
    assert.deepEqual(await ours(...words), await theirs(...words), words.join(" "));
  }
});

test("until /wait is there, it shows only the last page of a long session, and thinks that it still runs", async (t) => {
  const [theirs, ours] = await Promise.all([command(t, true), command(t, false)]);
  assert.deepEqual(await theirs("show", "cli-long"), [LONG, ""]);
  const [lines, said] = await ours("show", "cli-long");
  assert.ok(lines.length > 1 && lines.length < 200, `${lines.length}`);
  assert.deepEqual(lines, LONG.slice(-lines.length));
  // With /wait both have to be the same: then take this test away, and the sentence in README.md.
  assert.equal(said, "还在做，只显示最近的部分。\n");
});
