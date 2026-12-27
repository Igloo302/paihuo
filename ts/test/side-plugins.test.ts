/** paihuo.py and the new version side by side, with plugins. See side-cli.test.ts; what a check says of them is in check.test.ts. */

import assert from "node:assert/strict";
import { test } from "node:test";

import { Pair, stubPlugin } from "./side-cli-help.ts";

const isOver = ({ expired }: { readonly [field: string]: unknown }): boolean => expired === true;

test("tasks, and all that can become of them", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  const more = { run: "all", model: "m", effort: "high" };
  const all: [string, string, string?, object?][] = [
    ["plain", "stub:plain"], ["garbage", "stub:garbage"], ["ask", "stub:ask"], ["where", "stub:where", "x", { folder: pair.project }],
    ["mute", "stub:mute"], ["refusal", "stub:refusal"], ["limit", "stub:limit"], ["odd", "stub:odd"],
    ["loud", "echo:loud", "派活 there"], ["reads", "reads:ask"], ["env", "stub:env", '{"TEST_KEPT": "yes", "PAIHUO_FOLDERS": "x"}'], ["resumes", "resumes:plain"],
  ];
  for (let at = 0; at < all.length; at += 4) {
    const some = all.slice(at, at + 4);
    for (const [name, target, text = `派活 "$HOME" \\ ${name}`, fields = {}] of some) await pair.start(name, target, text, { ...more, report: name === "plain", ...fields });
    for (const [name] of some) await pair.over(name);
    for (const [name] of some) assert.equal(await pair.ask("POST", "/send", { sid: `$${name}`, text: name === "env" ? "{}" : "RESULT: next" }), 200, name);
    for (const [name] of some) await pair.over(name);
    for (const [name] of some) assert.equal(await pair.ask("POST", "/stop", { sid: `$${name}` }), 200, name);
    for (const [name] of some) await pair.over(name);
  }
  // These end by themselves, or for good with their turn.
  for (const [name, target] of [["dies", "stub:die"], ["leaves", "stub:leave"], ["late", "brief:hang"]] as const) {
    await pair.start(name, target, "x");
    await pair.until(name, isOver);
    await pair.over(name);
    assert.equal(await pair.ask("POST", "/send", { sid: `$${name}`, text: "x" }), 410, name);
  }
  // Not "leave": it depends on the moment whether it has an exit code of its own.
  for (const target of ["plain", "refusal", "limit", "mute", "die", "files"]) {
    await pair.start(`once-${target}`, `once:${target}`, target === "files" ? '{"make": ["a"], "hand": ["file://$F/a"]}' : "x", more);
    assert.equal(await pair.ask("POST", "/send", { sid: `$once-${target}`, text: "x" }), 400);
    await pair.over(`once-${target}`);
    for (const path of ["/send", "/stop", "/send"]) await pair.ask("POST", path, { sid: `$once-${target}`, text: "x" });
    await pair.over(`once-${target}`);
  }
  for (const path of ["/sessions", "/pending", "/wait?run=all&timeout=1", "/wait?run=all&summary=1&timeout=1"]) await pair.ask("GET", path);
  await pair.compareFiles();
  await pair.end("SIGKILL");
  await pair.begin(true);
  for (const path of ["/sessions", "/wait?run=all&summary=1", "/targets", "/health"]) await pair.ask("GET", path);
  for (const name of ["plain", "once-plain"]) for (const path of ["/send", "/archive", "/send"]) await pair.ask("POST", path, { sid: `$${name}`, text: "x" });
  await pair.compareFiles();
  await pair.end();
});

test("requests that start nothing, and what the lists say", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  for (const target of ["start-crash", "start-v2", "start-no-session", "nothing"]) {
    for (let n = 0; n < 2; n += 1) assert.equal(await pair.ask("POST", "/start", { target: `${target}:plain`, text: "x", model: "m", run: "r" }), 502, target);
  }
  for (const target of ["stub:", "stub:nope", "stub:Plain", "stub:plain:x", "wrong:plain", "twice:plain", "not-there:x", "Bad:x"]) {
    assert.equal(await pair.ask("POST", "/start", { target, text: "x", model: "m" }), 400, target);
  }
  for (const target of ["stub", "Stub:plain", "nobody:plain"]) assert.equal(await pair.ask("POST", "/start", { target, text: "x" }), 200, target);
  for (const folder of ["relative", "/", "~", `${pair.project}/nope`]) await pair.ask("POST", "/start", { target: "stub:plain", text: "x", folder });
  for (const field of ["model", "effort", "folder", "run"]) assert.equal(await pair.ask("POST", "/start", { target: "stub:plain", text: "x", [field]: 5 }), 400);
  const tool = (name: string, args: object): object => ({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name, arguments: args } });
  await pair.ask("POST", "/mcp", tool("targets", {}));
  await pair.ask("POST", "/mcp", tool("start", { target: "wrong:plain", text: "x" }));
  for (const path of ["/targets", "/health", "/sessions", "/a2a/stub:plain/.well-known/agent-card.json"]) await pair.ask("GET", path);
  await pair.compareFiles();
  await pair.end();
});

test("files that are handed back, and the folder of each session", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  const names = ["a b.png", "sub/c.txt", "派活.txt", "9.41\u202fAM.png"];
  const hand = ["file://$F/a%20b.png", "file://localhost$F/sub/c.txt", "file://$F/%E6%B4%BE%E6%B4%BB.txt", "file://$F/9.41%E2%80%AFAM.png", "file://$F/sub/../a%20b.png"];
  const bad = ["file://$F/none", "file://$F/../../../registry.json", "file://$F", "http://localhost$F/a%20b.png", null, 7];
  for (const [name, plugin] of [["one", "stub"], ["two", "resumes"], ["three", "loads"]] as const) {
    await pair.start(name, `${plugin}:files`, JSON.stringify({ make: names, hand: [...hand, ...bad] }));
    await pair.over(name);
    const turn = async (text: object): Promise<void> => {
      assert.equal(await pair.ask("POST", "/send", { sid: `$${name}`, text: JSON.stringify(text) }), 200);
      await pair.over(name);
    };
    await turn({});
    await turn({ hand: ["file://$F/sub/c.txt"], make: Array.from({ length: 21 }, (_, n) => `${n}`), link: { away: "/etc/hosts", here: "$F/a b.png" } });
    await turn({ hand: [...Array.from({ length: 21 }, (_, n) => `file://$F/${n}`), "file://$F/away", "file://$F/here"] });
    await pair.ask("GET", `/show?sid=$${name}&limit=0`);
    // Cut off in the middle: what came before it counts.
    assert.equal(await pair.ask("POST", "/send", { sid: `$${name}`, text: '{"hand": ["file://$F/1"], "hang": true}' }), 200);
    await pair.said(name);
    await pair.ask("POST", "/stop", { sid: `$${name}` });
    await pair.over(name);
    if (plugin !== "stub") await turn({ hand: ["file://$F/2"] });
  }
  await pair.compareFiles();
  await pair.end();
});

test("places, the limits of plugins, and the end", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  const start = (target: string): Promise<number> => pair.ask("POST", "/start", { target, text: "x" });
  await pair.start("first", "one:hang");
  assert.equal(await start("one:plain"), 429);
  await pair.start("other", "acp:ok");
  await pair.over("other");
  await pair.said("first");
  assert.equal(await pair.ask("POST", "/stop", { sid: "$first" }), 200);
  await pair.over("first");
  await pair.start("fails", "one:limit");
  await pair.over("fails");
  await pair.start("next", "one:plain"); // The one that has failed gives way.
  await pair.until("fails", isOver);
  await pair.over("next");
  assert.equal(await start("one:plain"), 429);
  for (const name of ["back-1", "back-2", "back-3"]) { // Two at a time, and the oldest one goes.
    await pair.start(name, "resumes:plain");
    await pair.over(name);
  }
  await pair.until("back-1", isOver);
  await pair.over("back-1");
  await pair.start("full", "stub:hang"); // For this one, too, one of them has to go.
  await pair.until("back-2", isOver);
  assert.equal(await pair.ask("POST", "/send", { sid: "$back-1", text: "again" }), 200);
  await pair.over("back-1");
  await pair.ask("GET", "/sessions");
  await pair.end(); // While one of them runs.
  await pair.compareFiles();
  await pair.begin();
  await pair.ask("GET", "/sessions");
  await pair.end();
});

test("conversations go on under the other version, with the plugin as it is then", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  const send = async (name: string, status = 200): Promise<void> => {
    assert.equal(await pair.ask("POST", "/send", { sid: `$${name}`, text: "more" }), status, name);
    if (status === 200) await pair.over(name);
  };
  await pair.start("a", "resumes:plain", "x", { model: "m", effort: "high" });
  await pair.start("b", "loads:where", "x", { folder: pair.project });
  for (const name of ["a", "b"]) await pair.over(name);
  for (const [turned, signal] of [[true, "SIGTERM"], [false, "SIGKILL"], [true, "SIGTERM"]] as const) {
    await pair.end(signal);
    await pair.begin(turned);
    for (const name of ["a", "b"]) await send(name);
    await pair.compareFiles();
  }
  pair.install(stubPlugin("resumes", "resume", { version: "2", accepts: [] }));
  assert.equal(await pair.ask("POST", "/stop", { sid: "$a" }), 200);
  await send("a");
  await pair.ask("POST", "/stop", { sid: "$a" });
  for (const more of [{ multi_turn: false }, { targets: ["other"] }, { api: 5 }]) {
    pair.install(stubPlugin("resumes", "resume", more));
    await send("a", "targets" in more ? 410 : 400);
    await pair.ask("POST", "/stop", { sid: "$a" });
  }
  await pair.compareFiles();
  await pair.end();
});

test("several tasks in one call", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  const targets = ["stub:plain", "once:plain", "echo:loud", "one:limit", "wrong:plain", "start-crash:plain", "stub:nope", "once:refusal", "cli:echo", "one:plain", "resumes:plain", "acp:ok", "once:die"];
  const tasks = [...targets.map((target) => ({ target })), { target: "stub:hang", timeout: 1 }];
  const batch = { run: "b", text: "RESULT: x", model: "m", effort: "e", max_concurrent: 1, wait: true, timeout: 19 };
  assert.equal(await pair.ask("POST", "/start", { ...batch, tasks }, "b"), 200);
  for (const more of ["", "&summary=0"]) await pair.ask("GET", `/wait?run=b&timeout=1${more}`);
  await pair.ask("GET", "/sessions");
  await pair.compareFiles();
  await pair.end();
});
