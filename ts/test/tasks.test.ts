/** Which agent gets a task. What a command does with it is in cli.test.ts, what an agent that stays does in acp.test.ts, and several at once are in batch.test.ts. */

import assert from "node:assert/strict";
import { chmodSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import type { Answer, Caller, StartQuestion } from "../src/core/core.ts";
import { writeSpeakers } from "./acp-help.ts";
import { cliVectors, shell, writeTargets } from "./cli-help.ts";
import { installation } from "./core-help.ts";
import { enable, writePlugin } from "./plugin-help.ts";

const me: Caller = { hop: false, may: "all", gone: new AbortController().signal };
const TASK: StartQuestion = { target: "cli:echo", text: "x", report: false, run: null, folder: null, model: null, effort: null };
const later = (what: string): Answer => ({ status: 501, body: { error: `${what} is not in the TypeScript version of paihuo yet` } });

async function begun(t: TestContext, sessions: object = {}) {
  const place = installation(t, { sessions });
  const { folder, say } = place;
  const home = join(folder, "home");
  mkdirSync(home);
  writeTargets(folder, [shell("echo", 'echo "RESULT: $1"')]);
  const config = (name: string, rows: unknown): void => writeFileSync(join(folder, name), JSON.stringify(rows));
  writeSpeakers(folder, { echo: 'open; say "RESULT: $PWD"; over; hear' });
  config("a2a-targets.json", [{ name: "far", url: "http://127.0.0.1:1/" }]);
  config("nodes.json", [{ name: "box", url: "http://127.0.0.1:1/", token_file: "x" }]);
  writePlugin(folder, "echo", { script: 'open; say "RESULT: $PWD"; over; hear', accepts: ["effort"] });
  // The first one would like to be a node.
  enable(folder, "echo", "box/echo", "bad");
  const core = await Core.prepare({ folder, home, keepDays: 0, say, environment: process.env });
  await core.begin();
  t.after(() => core.stopAgents().then(() => core.end()));
  return { ...place, core, home, start: (task: Partial<StartQuestion>) => core.start(me, { ...TASK, ...task }) };
}

test("what has its own step says so, and what is not there is refused", async (t) => {
  const { core, start, home } = await begun(t, { "acp-1": { kind: "acp" }, "a2a-1": { kind: "a2a" }, "box/cli-1": { node: "box" } });
  assert.deepEqual(await start({ target: "a2a:far" }), later("/start for a2a: targets"));
  for (const target of ["box/cli:x", "box/echo:one"]) assert.deepEqual(await start({ target }), later("/start on another machine"));
  assert.deepEqual(await start({ target: "echo:none" }), { status: 400, body: { error: "unknown echo target" } });
  assert.deepEqual(await start({ target: "bad:one" }), { status: 400, body: { error: "plugin cannot be used", stderr: "there is no plugins/bad/plugin.json" } });
  for (const kind of ["acp", "a2a", "cli", "grokbot", "gemini", "doubao"]) {
    assert.deepEqual(await start({ target: `${kind}:none` }), { status: 400, body: { error: `unknown ${kind} target` } });
  }
  assert.deepEqual(await core.send(me, { sid: "a2a-1", text: "x" }), later("/send for a2a: sessions"));
  assert.deepEqual(await core.stop(me, "a2a-1"), later("/stop for a2a: sessions"));
  assert.deepEqual(await core.send(me, { sid: "acp-1", text: "x" }), { status: 410, body: { error: "acp session expired" } });
  const gone = { status: 410, body: { error: "node is gone" } };
  assert.deepEqual([await core.send(me, { sid: "box/cli-1", text: "x" }), await core.stop(me, " box/cli-1 ")], [gone, gone]);
  // Without Vibe Island as in Python. If it is there, nobody may think that it has failed.
  for (const target of ["claude", "echo", "Echo:one", "ech:one", "echo2:one", ":one"]) assert.equal((await start({ target })).body["exit_code"], 127, target);
  mkdirSync(join(home, ".vibe-island/bin"), { recursive: true });
  writeFileSync(join(home, ".vibe-island/bin/island"), "");
  chmodSync(join(home, ".vibe-island/bin/island"), 0o755);
  assert.deepEqual(await start({ target: "claude" }), later("/start for Vibe Island"));
  assert.deepEqual([await core.send(me, { sid: "none", text: "x" }), await core.stop(me, "none")], ["/send", "/stop"].map((what) => later(`${what} for Vibe Island`)));
});

test("a task that names what its target cannot use is told so, if it has begun", async (t) => {
  const { core, start } = await begun(t);
  for (const [target, activity, ignored] of [
    ["cli:echo", "done", ["model", "effort"]], ["acp:echo", "waiting_for_input", ["model", "effort"]], ["echo:one", "waiting_for_input", ["model"]],
  ] as const) {
    const { body } = await start({ target, model: "m", effort: "high", report: true, run: "r" });
    assert.deepEqual([body["ignored"], body["run"]], [ignored, "r"]);
    const sid = String(body["sid"]);
    assert.equal((await core.wait(me, { sid, timeout: 20 })).body["activity"], activity);
    const shown = await core.show(me, { sid, limit: null, offset: 0, extract: "" });
    assert.ok(String(shown.body["stdout"]).includes(target === "cli:echo" ? cliVectors.words.REPORT_SUFFIX : "/workspace"));
    assert.equal((await core.stop(me, sid)).status, 200);
    assert.equal((await core.archive(me, sid)).status, 200);
  }
  assert.deepEqual((await start({ target: "cli:none", model: "m" })).body, { error: "unknown cli target" });
});

test("no agent gets a token, also if the file that names it has changed since", async (t) => {
  const { folder, say, log } = installation(t, null);
  writeTargets(folder, [shell("env", "env")]);
  writeSpeakers(folder, { env: "env >&2; open; over; hear" });
  const [nodes, environment] = [join(folder, "nodes.json"), { PATH: process.env["PATH"], BOX_KEY: "secret", KEPT: "yes" }];
  writeFileSync(nodes, '[{"name": "box", "token_env": "BOX_KEY"}]');
  const core = await Core.prepare({ folder, home: "/nonexistent", keepDays: 0, say, environment });
  await core.begin();
  t.after(() => core.stopAgents().then(() => core.end()));
  writeFileSync(nodes, "[");
  const { sid } = (await core.start(me, { ...TASK, target: "cli:env" })).body;
  await core.wait(me, { sid: String(sid), timeout: 20 });
  const shown = String((await core.show(me, { sid: String(sid), limit: null, offset: 0, extract: "" })).body["stdout"]);
  assert.ok(shown.includes("KEPT=yes") && !shown.includes("secret"), shown);
  const other = (await core.start(me, { ...TASK, target: "acp:env" })).body;
  const variables = readFileSync(log(`${other["sid"]}.stderr.log`), "utf8");
  assert.ok(variables.includes("KEPT=yes") && !variables.includes("secret"), variables);
});

test("whoever may not do everything may do none of it", async (t) => {
  const { core } = await begun(t);
  const inbox: Caller = { ...me, may: { inbox: "x" } };
  const answers = await Promise.all([
    core.start(inbox, TASK), core.send(inbox, { sid: "cli-1", text: "x" }), core.stop(inbox, "cli-1"),
    core.startBatch(inbox, { run: null, tasks: [{ id: "t1", task: TASK, limit: null }], timeout: null, most: 4 }),
  ]);
  assert.deepEqual(answers.map(({ status }) => status), [403, 403, 403, 403]);
});
