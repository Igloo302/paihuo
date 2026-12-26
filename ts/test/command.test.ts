import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { talker, writeTargets } from "./cli-help.ts";
import { PYTHON, folder } from "./help.ts";
import { ROOT, served } from "./http-help.ts";

const OVER = { target: "cli:x", kind: "cli", at: "2026-12-24T01:02:03Z", activity: "done", result: "fine" };
const SHORT = ["one", "two", "RESULT: fine"];
const LONG = Array.from({ length: 400 }, (_, n) => `line ${n} ${"-".repeat(50)}`);
const TALKS = 'case "$3" in long*) sleep 2;; hang*) sleep 30;; bad*) echo "no credit" >&2; exit 3;; esac; echo "$1"; echo "RESULT: $3"';
/** What is never the same: ids, moments, and the times that something took. */
const CHANGING = /cli-[0-9a-f]{8}(?:-[0-9a-f-]{27})?|run-[0-9a-f]{12}|\d\d-\d\d \d\d:\d\d|"duration_sec":[^,}]*/g;

interface Said {
  readonly out: string;
  readonly err: string;
  readonly code: number | null;
}
type Say = (...words: string[]) => Promise<Said>;

/** What `paihuo` says to a server that runs in this folder. */
async function command(t: TestContext, place: string, old: boolean): Promise<Say> {
  const project = folder(t);
  const { port } = await served(t, { folder: place, old, env: { PAIHUO_FOLDERS: project } });
  const env = { PATH: process.env["PATH"] ?? "", HOME: "/nonexistent/home", PAIHUO_HOME: place, PAIHUO_PORT: String(port) };
  return async (...words) => {
    // Not spawnSync(): somebody has to read what the server says meanwhile.
    const child = spawn(PYTHON, [join(ROOT, "paihuo_cli.py"), ...words], { cwd: project, env, stdio: ["ignore", "pipe", "pipe"] });
    let [out, err] = ["", ""];
    child.stdout.setEncoding("utf8").on("data", (piece: string) => (out += piece));
    child.stderr.setEncoding("utf8").on("data", (piece: string) => (err += piece));
    const code = await new Promise<number | null>((resolve) => child.on("close", resolve));
    return { out: out.replaceAll(project, "$PROJECT"), err: err.replaceAll(project, "$PROJECT"), code };
  };
}

/** The same with two finished sessions. */
async function withPast(t: TestContext, old: boolean): Promise<Say> {
  const place = folder(t);
  const entry = { ...OVER, expired: true, settled: true };
  writeFileSync(join(place, "registry.json"), JSON.stringify({ sessions: { "cli-short": entry, "cli-long": entry } }));
  mkdirSync(join(place, "logs"));
  for (const [sid, lines] of [["cli-short", SHORT], ["cli-long", LONG]] as const) {
    writeFileSync(join(place, `logs/${sid}.md`), `${lines.join("\n")}\n`);
  }
  return command(t, place, old);
}

test("the command of the Python version works with this one", async (t) => {
  const [theirs, ours] = await Promise.all([withPast(t, true), withPast(t, false)]);
  assert.deepEqual(await ours("show", "cli-short"), { out: `${SHORT.join("\n")}\n`, err: "", code: 0 });
  assert.deepEqual(await ours("show", "cli-long"), { out: `${LONG.join("\n")}\n`, err: "", code: 0 }); // Page by page.
  const both = ["cli-short", "cli-long"];
  for (const words of [
    ["targets"], ["sessions"], ["sessions", "--json"], ["show", "cli-short", "--json"], ["show", "cli-long", "--json"],
    ["wait", "cli-short"], ["wait", ...both], ["wait", ...both, "--json"], ["wait", "cli-short", "--timeout", "5"],
  ]) {
    assert.deepEqual(await ours(...words), await theirs(...words), words.join(" "));
  }
});

test("it hands out tasks, waits for them, goes on with them and ends them", async (t) => {
  const says = await Promise.all([true, false].map((old) => {
    const place = folder(t);
    writeTargets(place, [talker("talks", TALKS)]);
    return command(t, place, old);
  }));
  /** The session that each side has named last. */
  let sids: readonly string[] = [];
  /** The same words to both. "SID" stands for the session. */
  const both = async (code: number, ...words: string[]): Promise<string> => {
    const all = await Promise.all(says.map((say, side) => say(...words.map((word) => (word === "SID" ? (sids[side] ?? "") : word)))));
    const [theirs, ours] = all.map(({ out, err }) => `${out}\n${err}`);
    if (words[0] === "run") sids = [theirs, ours].map((text) => /cli-[0-9a-f-]+/.exec(text ?? "")?.[0] ?? "");
    assert.equal(ours?.replace(CHANGING, "#"), theirs?.replace(CHANGING, "#"), words.join(" "));
    assert.deepEqual(all.map((said) => said.code), [code, code], words.join(" "));
    return all[1]?.out ?? "";
  };
  assert.equal(await both(0, "run", "cli:talks", "hello"), "hello\n");
  assert.equal(await both(0, "run", "cli:talks", "long one"), "long one\n"); // Longer than /start waits for it.
  assert.match(await both(1, "run", "cli:talks", "bad one"), /^FAIL exit 3: no credit\n/);
  await both(0, "run", "cli:talks", "hello", "--json", "--model", "m");
  await both(0, "run", "cli:talks", "hang on", "--no-wait");
  await both(4, "wait", "SID", "--timeout", "1");
  await both(0, "cancel", "SID");
  assert.equal(await both(0, "send", "SID", "and now"), "and now\n");
  assert.equal(await both(0, "show", "SID"), "--resume\nRESULT: and now\n");
  await both(0, "sessions");
});
