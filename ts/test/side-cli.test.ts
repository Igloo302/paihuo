/**
 * paihuo.py and the new version side by side, with tasks: the same stand-ins do the same on both.
 *
 * Where the answers or the files differ, the new version is wrong, unless DIFFERENT says why not.
 */

import assert from "node:assert/strict";
import { test } from "node:test";

import { cliVectors } from "./cli-help.ts";
import { Pair } from "./side-cli-help.ts";

/** The questions with other answers, and why. That of a log only the last 32 MB count is in ts/README.md. */
const DIFFERENT: Readonly<Record<string, string>> = {
  'POST /start {"target":"gemini:web","text":"x","run":"r"}': "the bridges come later; paihuo.py says that they are switched off",
  'POST /start {"tasks":[{"target":"cli:nope"},{"target":"cli:nope"}],"text":"x"}': "batches with more than one task come later",
};
const QUICK = "echo silent half fail dies terminal reads where names leaves brief field json argv none slow".split(" ");
const TALKS = ["ours", "theirs", "talks"];

test("tasks, and all that can become of them", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  for (let at = 0; at < QUICK.length; at += 4) {
    const some = QUICK.slice(at, at + 4);
    for (const name of some) {
      const more = name === "where" ? { folder: ` ${pair.project}/. ` } : { run: "all", report: name === "echo" };
      await pair.start(name, `cli:${name}`, `-派活 "$HOME" \\ $& ${name}`, more);
    }
    for (const name of some) await pair.over(name);
  }
  await pair.start("json-good", "cli:json", '{"out": {"text": "a\\nRESULT: b"}}');
  await pair.start("json-odd", "cli:json", "[".repeat(100_000));
  await pair.start("long", "cli:echo", "派活 \u{1f600}".repeat(3000), { model: "m", effort: "high" });
  for (const name of ["json-good", "json-odd", "long"]) await pair.over(name);
  await pair.start("loud", "cli:loud");
  await pair.over("loud");
  // As `paihuo run` sends one task.
  for (const [n, target] of ["cli:echo", "cli:fail", "cli:silent", "cli:nope"].entries()) {
    const batch = { run: `b-${n}`, tasks: [{ target, model: "m" }], text: "x", report: true, wait: true, timeout: 20 };
    assert.equal(await pair.ask("POST", "/start", batch), 200);
    assert.equal(await pair.ask("POST", "/start", batch), 409);
    for (const more of ["", "&summary=0"]) assert.equal(await pair.ask("GET", `/wait?run=b-${n}&timeout=1${more}`), 200);
  }
  for (const path of ["/sessions", "/pending", "/wait?run=all&timeout=1", "/wait?run=all&summary=1&timeout=1"]) await pair.ask("GET", path);
  await pair.compareFiles();
  // Another start finds all of it as it was.
  await pair.end("SIGKILL");
  await pair.begin();
  for (const path of ["/sessions", "/wait?run=all&summary=1"]) await pair.ask("GET", path);
  await pair.compareFiles();
  await pair.end();
});

test("requests that start nothing", async (t) => {
  const pair = new Pair(t, DIFFERENT);
  await pair.begin();
  await pair.start("done", "cli:echo");
  await pair.over("done");
  await pair.start("talk", "cli:talks");
  await pair.over("talk");
  const post = (path: string, body: string | object): Promise<number> => pair.ask("POST", path, body);
  for (const { json, error } of [...cliVectors.starts, ...cliVectors.batches]) if (error !== null) await post("/start", json);
  for (const { json, error } of cliVectors.sends) if (error !== null) await post("/send", json);
  const targets = ["cli:nope", "cli:", "cli", "cli: echo", "CLI:echo", "cli:bad", "acp:nope", "a2a:nope", "grokbot:x", "gemini:x", "gemini:web"];
  for (const target of [...targets, "claude", "box/cli:x", "x:y", ":", "派活"]) await post("/start", { target, text: "x", run: "r" });
  const folders = ["relative", "/", "/nope", "~", "~/x", `${pair.project}/nope`, `${pair.project}\0`, "x".repeat(5000)];
  for (const folder of folders) await post("/start", { target: "cli:echo", text: "x", folder });
  await post("/start", { tasks: [{ target: "cli:nope" }, { target: "cli:nope" }], text: "x" });
  assert.deepEqual([...pair.seen].toSorted(), Object.keys(DIFFERENT).toSorted());
  const sids = ["cli-nope", "cli-", "acp-nope", "nope", "box/cli-1", "$done", " $talk ", "cli", "x".repeat(5000)];
  for (const path of ["/stop", "/archive", "/send"]) {
    for (const sid of sids) await post(path, { sid, text: "x", steer: true });
    for (const body of ["", "[]", '{"sid": " "}', '{"sid": 5, "text": 5}']) await post(path, body);
  }
  await pair.compareFiles();
  await pair.end();
});

test("conversations go on, end, and go on after a restart, also under the other version", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  const post = async (path: string, name: string, text: string, status: number): Promise<void> => {
    assert.equal(await pair.ask("POST", path, { sid: `$${name}`, text }), status, `${path} ${name}`);
  };
  for (const name of TALKS) await pair.start(name, `cli:${name}`, "one", name === "talks" ? { folder: pair.project } : {});
  for (const name of TALKS) await pair.over(name);
  for (const text of ["two", "fail", "-x {id} {prompt} {session} $&", "move", "mute", "go on"]) {
    for (const name of TALKS) await post("/send", name, text, 200);
    for (const name of TALKS) await pair.over(name);
    for (const name of TALKS) await post("/stop", name, "", 200);
  }
  await pair.start("never", "cli:theirs", "mute"); // It ends before it has said its id.
  await pair.over("never");
  await post("/send", "never", "x", 410);
  await post("/stop", "never", "", 200);
  await pair.compareFiles();
  // Each folder goes to the other version, and back again.
  for (const turned of [true, false]) {
    await pair.end(turned ? "SIGTERM" : "SIGKILL");
    await pair.begin(turned);
    await pair.ask("GET", "/sessions");
    for (const name of TALKS) {
      await post("/send", name, "again", 200);
      await pair.over(name);
    }
    await pair.compareFiles();
  }
  await post("/archive", "ours", "", 200);
  await post("/send", "ours", "x", 410);
  await post("/stop", "ours", "", 200);
  for (const path of ["/sessions", "/show?sid=$ours"]) await pair.ask("GET", path);
  await pair.compareFiles();
  await pair.end();
});

test("stops, places and the end", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  const names = ["one", "two", "three", "four"];
  for (const name of names) await pair.start(name, name === "four" ? "cli:stubborn" : "cli:hangs");
  for (const name of names) await pair.said(name);
  assert.equal(await pair.ask("POST", "/start", { target: "cli:echo", text: "x" }), 429);
  for (const path of ["/wait?timeout=1&sid=$one", "/show?sid=$one", "/show?extract=result&sid=$one", "/sessions"]) await pair.ask("GET", path);
  await pair.ask("POST", "/stop", { sid: "$one" });
  await pair.ask("POST", "/archive", { sid: "$two" });
  await pair.ask("POST", "/stop", { sid: "$four" });
  for (const name of ["one", "two", "four"]) await pair.over(name);
  await pair.start("talk", "cli:talks", "hang");
  await pair.said("talk");
  assert.equal(await pair.ask("POST", "/send", { sid: "$talk", text: "x" }), 409);
  await pair.ask("POST", "/stop", { sid: "$talk" });
  await pair.over("talk");
  assert.equal(await pair.ask("POST", "/send", { sid: "$talk", text: "next" }), 200);
  await pair.over("talk");
  assert.equal(await pair.ask("POST", "/send", { sid: "$talk", text: "hang" }), 200);
  await pair.said("talk");
  await pair.end(); // While two of them run.
  await pair.compareFiles();
  await pair.begin();
  await pair.ask("GET", "/sessions");
  await pair.start("cut", "cli:talks", "hang");
  await pair.said("cut");
  await pair.end("SIGKILL");
  await pair.begin();
  // The command is still there, and nobody here can stop it.
  for (const path of ["/send", "/stop", "/send"]) assert.equal(await pair.ask("POST", path, { sid: "$cut", text: "x" }), 409);
  await pair.over("cut");
  await pair.ask("POST", "/archive", { sid: "$cut" });
  await pair.compareFiles();
  await pair.endAgents();
});
