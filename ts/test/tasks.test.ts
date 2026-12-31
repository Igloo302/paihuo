/** Which agent gets a task. What a command does with it is in cli.test.ts, what an agent that stays does in acp.test.ts, those on other machines are in a2a.test.ts and node-sessions.test.ts, and several at once are in batch.test.ts. */

import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import type { Caller, StartQuestion } from "../src/core/core.ts";
import { writeSpeakers } from "./acp-help.ts";
import { Far, task } from "./a2a-help.ts";
import { cliVectors, shell, writeTargets } from "./cli-help.ts";
import { installation } from "./core-help.ts";
import { writeIsland } from "./island-help.ts";
import { enable, writePlugin } from "./plugin-help.ts";

const me: Caller = { hop: false, may: "all", gone: new AbortController().signal };
const TASK: StartQuestion = { target: "cli:echo", text: "x", report: false, run: null, folder: null, model: null, effort: null };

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
  const core = await Core.prepare({ folder, home, keepDays: 0, say, environment: process.env, running: async () => "" });
  await core.begin();
  t.after(() => core.stopAgents().then(() => core.end()));
  return { ...place, core, home, start: (task: Partial<StartQuestion>) => core.start(me, { ...TASK, ...task }) };
}

test("the name says who gets a task, and what is not there is refused", async (t) => {
  const { core, start } = await begun(t, { "acp-1": { kind: "acp" }, "a2a-1": { kind: "a2a", expired: true }, "old/cli-1": { node: "old" } });
  const none = { error: "node unreachable", node: "box", stderr: "token_file cannot be read: No such file or directory" };
  for (const target of ["box/cli:x", "box/echo:one"]) assert.deepEqual(await start({ target }), { status: 502, body: none });
  assert.deepEqual(await start({ target: "echo:none" }), { status: 400, body: { error: "unknown echo target" } });
  assert.deepEqual(await start({ target: "bad:one" }), { status: 400, body: { error: "plugin cannot be used", stderr: "there is no plugins/bad/plugin.json" } });
  for (const kind of ["acp", "a2a", "cli", "gemini"]) {
    assert.deepEqual(await start({ target: `${kind}:none` }), { status: 400, body: { error: `unknown ${kind} target` } });
  }
  for (const kind of ["grokbot", "doubao"]) {
    const hint =
      `${kind}:none is a plugin now, and it is not installed here: copy experimental/${kind} of the paihuo repository ` +
      `to plugins/${kind} and list it in plugins.json, see https://github.com/Igloo302/paihuo/tree/main/experimental`;
    assert.deepEqual(await start({ target: `${kind}:none` }), { status: 400, body: { error: hint } });
  }
  assert.deepEqual(await core.send(me, { sid: "a2a-1", text: "x" }), { status: 410, body: { error: "a2a session expired" } });
  assert.deepEqual(await core.send(me, { sid: "acp-1", text: "x" }), { status: 410, body: { error: "acp session expired" } });
  const gone = { status: 410, body: { error: "node is gone" } };
  assert.deepEqual([await core.send(me, { sid: "old/cli-1", text: "x" }), await core.stop(me, " old/cli-1 ")], [gone, gone]);
});

test("what is none of ours goes to Vibe Island", async (t) => {
  const { core, start, home } = await begun(t);
  const targets = ["claude", "echo", "Echo:one", "ech:one", "echo2:one", ":one"];
  for (const target of targets) assert.equal((await start({ target })).body["exit_code"], 127, target);
  const path = writeIsland(home, 'printf "%s|" "$@"');
  for (const target of targets) assert.deepEqual((await start({ target, model: "m" })).body, { exit_code: 0, stdout: `start|${target}|x|--model|m|`, stderr: "" });
  const answers = [await core.send(me, { sid: " none ", text: "x" }), await core.stop(me, "none"), await core.archive(me, "none"), await core.resume(me, "restart", "none")];
  assert.deepEqual(answers.map(({ body }) => body["stdout"]), ["send|none|x|", "stop|none|", "archive|none|", "restart|none|"]);
  writeFileSync(path, "#!/bin/sh\necho no >&2; exit 3");
  assert.deepEqual((await start({ target: "claude" })).body, { exit_code: 3, stdout: "", stderr: "no\n" }); // Nobody knows which programs run.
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

test("an agent on another machine gets the text and nothing else", async (t) => {
  const { core, folder, start, home } = await begun(t);
  const far = (await Far.listening(t)).script("SendMessage", task("completed", { outputs: ["RESULT: one"] }), task("completed", { outputs: ["two"] }));
  writeFileSync(join(folder, "a2a-targets.json"), JSON.stringify([{ name: "far", url: far.url }]));
  const all = { target: "a2a:far", text: "do it", folder: `${home}/secret`, model: "secret", effort: "secret", run: "secret", report: true };
  const { status, body } = await start(all);
  const sid = String(body["sid"]);
  assert.deepEqual([status, body["ignored"], body["run"]], [200, ["folder", "model", "effort"], "secret"]);
  const { body: over } = await core.wait(me, { run: "secret", timeout: 20, summary: true });
  assert.match(String(over["summary"]), /^1\/1 ok\n- \[ok\] a2a:far \(a2a-[0-9a-f-]+\): one$/);
  assert.equal((await core.send(me, { sid: sid.slice(0, 12), text: "more" })).status, 200);
  await core.wait(me, { sid, timeout: 20 });
  assert.equal((await core.show(me, { sid, limit: null, offset: 0, extract: "result" })).body["found"], false);
  assert.equal((await core.archive(me, sid)).status, 200);
  assert.deepEqual(await core.send(me, { sid, text: "x" }), { status: 410, body: { error: "a2a session expired" } });
  assert.deepEqual(far.messages().map(({ parts }) => parts), [[{ text: `do it\n\n${cliVectors.words.REPORT_SUFFIX}` }], [{ text: "more" }]]);
  const sent = JSON.stringify(far.heard);
  for (const secret of ["secret", sid.slice(4), folder]) assert.ok(!sent.includes(secret), secret);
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
