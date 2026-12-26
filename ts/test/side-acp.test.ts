/** paihuo.py and the new version side by side, with agents that stay between their turns. See side-cli.test.ts. */

import assert from "node:assert/strict";
import { test } from "node:test";

import { Pair } from "./side-cli-help.ts";

/** Those that come to an end in each turn, whatever that is. */
const QUICK = (
  "ok long wide emoji lone first-only slow-second tool-between message-ids same-message update-inside-text quiet-tool refusal permission " +
  "big-permission rpc-error wrapped-error result-then-error bad-text-error cwd echo silent gives-up mock reads garbage"
).split(" ");
const WAYS = ["ways-resume", "ways-load", "ways-missing-load", "ways-missing", "ways-none"];
const isOver = ({ expired }: { readonly [field: string]: unknown }): boolean => expired === true;

test("tasks, and all that can become of them", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  for (let at = 0; at < QUICK.length; at += 4) {
    const some = QUICK.slice(at, at + 4);
    for (const name of some) await pair.start(name, `acp:${name}`, `派活 "$HOME" \\ ${name}`, { run: "all", report: name === "echo", model: "m" });
    for (const name of some) await pair.over(name);
    for (const name of some) assert.equal(await pair.ask("POST", "/send", { sid: `$${name}`, text: "RESULT: next" }), 200, name);
    for (const name of some) await pair.over(name);
    for (const name of some) assert.equal(await pair.ask("POST", "/stop", { sid: `$${name}` }), 200, name);
    for (const name of some) await pair.over(name);
    assert.equal(await pair.ask("POST", "/send", { sid: `$${some[0]}`, text: "x" }), 410);
  }
  // These end by themselves, or for good with their turn.
  for (const name of ["crash-in-turn", "crash-with-child", "exit-after", "exit-slowly", "brief"]) {
    await pair.start(name, `acp:${name}`, "x", { folder: pair.project });
    await pair.until(name, isOver);
    await pair.over(name);
    assert.equal(await pair.ask("POST", "/send", { sid: `$${name}`, text: "x" }), 410, name);
  }
  for (const target of ["acp:v2", "acp:auth", "acp:crash", "acp:none"]) assert.equal(await pair.ask("POST", "/start", { target, text: "x", run: "none" }), 502, target);
  for (const path of ["/sessions", "/pending", "/wait?run=all&timeout=1", "/wait?run=all&summary=1&timeout=1", "/wait?run=none"]) await pair.ask("GET", path);
  await pair.compareFiles();
  await pair.end("SIGKILL");
  await pair.begin(true);
  for (const path of ["/sessions", "/wait?run=all&summary=1"]) await pair.ask("GET", path);
  await pair.compareFiles();
  await pair.end();
});

test("requests that start nothing", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  for (const target of ["acp:", "acp", "acp: ok", "ACP:ok", "acp:bad", "acp:nope"]) await pair.ask("POST", "/start", { target, text: "x", run: "r" });
  for (const folder of ["relative", "/", "~", `${pair.project}/nope`]) await pair.ask("POST", "/start", { target: "acp:ok", text: "x", folder });
  for (const sid of ["acp-nope", "acp-", "acp"]) for (const path of ["/send", "/stop", "/archive"]) await pair.ask("POST", path, { sid, text: "x" });
  await pair.compareFiles();
  await pair.end();
});

test("stops, archives, places and the end", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  const post = async (path: string, name: string, status: number): Promise<void> => {
    assert.equal(await pair.ask("POST", path, { sid: `$${name}`, text: "x" }), status, `${path} ${name}`);
  };
  await pair.start("polite", "acp:cancellable");
  await pair.start("leaves", "acp:exit-on-cancel");
  await pair.start("deaf", "acp:hang", "x", { run: "r" });
  await pair.start("idle", "acp:ok");
  await pair.over("idle");
  assert.equal(await pair.ask("POST", "/start", { target: "acp:ok", text: "x" }), 429); // Also an idle one has a place.
  await pair.ask("GET", "/wait?run=r&timeout=1&summary=1");
  await post("/send", "deaf", 409);
  await Promise.all([post("/stop", "polite", 200), post("/stop", "leaves", 200), post("/archive", "deaf", 200), post("/archive", "idle", 200)]);
  for (const name of ["polite", "leaves", "deaf", "idle"]) {
    await pair.over(name);
    await post("/send", name, 410);
    await post("/stop", name, 200);
  }
  // One whose turn has failed gives way, and of all others only those that can come back.
  for (const name of ["fails", "keeps", "both", "loads"]) {
    await pair.start(name, { fails: "acp:wrapped-error", keeps: "acp:ok", both: "acp:ways-resume", loads: "acp:ways-load" }[name] ?? "", "one");
    await pair.over(name);
  }
  for (const [name, gone] of [["next-1", "both"], ["next-2", "loads"], ["next-3", "fails"]] as const) {
    await pair.start(name, "acp:hang");
    await pair.until(gone, isOver);
    await pair.over(gone);
  }
  assert.equal(await pair.ask("POST", "/start", { target: "acp:ok", text: "x" }), 429);
  await post("/send", "both", 429);
  await post("/stop", "next-1", 200);
  await post("/send", "both", 200);
  await pair.over("both");
  await pair.ask("GET", "/sessions");
  await pair.end(); // While three of them run, or could.
  await pair.compareFiles();
  await pair.begin();
  await pair.ask("GET", "/sessions");
  await pair.end();
});

test("conversations go on after every end, also under the other version", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  const send = async (name: string, text: string, status = 200): Promise<void> => {
    assert.equal(await pair.ask("POST", "/send", { sid: `$${name}`, text }), status, `${name} ${text}`);
    if (status === 200) await pair.over(name);
  };
  const stop = (name: string): Promise<number> => pair.ask("POST", "/stop", { sid: `$${name}` });
  for (const name of WAYS) {
    await pair.start(name, `acp:${name}`, "one", { folder: name === "ways-load" ? pair.project : undefined });
    await pair.over(name);
    await stop(name);
  }
  const forgets = ["ways-missing", "ways-none"];
  for (const name of WAYS) await send(name, "two", forgets.includes(name) ? 410 : 200);
  const goOn = WAYS.filter((name) => !forgets.includes(name));
  for (const text of ["ask", "die", "quiet", "three"]) for (const name of goOn) await send(name, text);
  await pair.compareFiles();
  for (const [turned, signal] of [[true, "SIGTERM"], [false, "SIGKILL"]] as const) {
    await pair.end(signal);
    await pair.begin(turned);
    await pair.ask("GET", "/sessions");
    for (const name of goOn) await send(name, "again");
    await pair.compareFiles();
  }
  // Cut off in the middle, and then opened by the other version.
  assert.equal(await pair.ask("POST", "/send", { sid: "$ways-load", text: "hang" }), 200);
  await pair.said("ways-load");
  await pair.end("SIGKILL");
  await pair.begin(true);
  await pair.over("ways-load");
  await send("ways-load", "last");
  await pair.ask("POST", "/archive", { sid: "$ways-load" });
  await send("ways-load", "x", 410);
  await pair.compareFiles();
  await pair.end();
});

test("several tasks in one call, commands among them", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  const names = ["ok", "echo", "ways-resume", "crash", "refusal", "wrapped-error", "nope", "silent", "crash-in-turn", "ok", "cancellable"];
  const tasks = names.map((name) => ({ target: `acp:${name}`, ...(name === "cancellable" ? { timeout: 1 } : {}) }));
  const batch = { run: "b", text: "RESULT: x", model: "m", max_concurrent: 1, wait: true, timeout: 19 };
  assert.equal(await pair.ask("POST", "/start", { ...batch, tasks: [...tasks, { target: "cli:echo" }, { target: "acp:ok" }] }, "b"), 200);
  for (const more of ["", "&summary=0"]) await pair.ask("GET", `/wait?run=b&timeout=1${more}`);
  await pair.ask("GET", "/sessions");
  await pair.ask("POST", "/send", { sid: "$b-t3", text: "two" });
  await pair.over("b-t3");
  await pair.compareFiles();
  await pair.end();
});
