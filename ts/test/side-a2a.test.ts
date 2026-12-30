/** paihuo.py and the new version side by side, as clients of A2A agents. See side-cli.test.ts. */

import assert from "node:assert/strict";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { Far, Fault, Raw, holds, message, task } from "./a2a-help.ts";
import type { Reply } from "./a2a-help.ts";
import { until } from "./help.ts";
import { Pair, TOKEN } from "./side-cli-help.ts";

/** What an agent answers to a message, and to the questions that follow. */
interface Agent {
  readonly send?: readonly Reply[];
  readonly get?: readonly Reply[];
  readonly cancel?: Reply;
  readonly list?: Reply;
  readonly version?: string;
  readonly card?: Reply;
  /** In the config. `path` comes after the address. */
  readonly more?: { readonly path?: string; readonly [field: string]: unknown };
}

const CARD = "/.well-known/agent-card.json";
const WORKING = task("working");
const old = (state: string, more: object = {}): object => task(state, { ...more, old: true });
const [PNG, WORDS] = [{ raw: "eA==", filename: "a\nb.png", mediaType: "image/png" }, ["I ran", " the", "", " tests", ".\n", "RESULT", ":", " 3 of", " 40", " fail"].map((text) => ({ text }))];
const interfaces = (more: object) => ({ supportedInterfaces: [{ url: "/rpc", protocolBinding: "JSONRPC", protocolVersion: "1.0", ...more }] });

/** As text it is 2.6 MB, for each of its 4,000 numbers is on a line of its own, behind 602 spaces. */
const DEEP = Array.from({ length: 300 }).reduce<unknown>((inner) => [inner], Array(4000).fill(0));

/** Those that come to an end by themselves. The second message is another task. */
const QUICK: Readonly<Record<string, Agent>> = {
  plain: { send: [task("completed", { outputs: ["It works.\nRESULT: fine"] }), task("completed", { outputs: ["two"] })] },
  words: { send: [message("Hi \u{1f600}.\n  RESULT: greeted  "), message("RESULT: FAIL no")] },
  works: { send: [task("submitted", { contextId: "its-own" }), WORKING], get: [task("working", { note: "I look" }), task("unspecified", { outputs: ["half"] }), task("completed", { outputs: ["RESULT: done"], note: "Bye." })] },
  old: { version: "0.3", send: [old("submitted"), old("completed", { outputs: ["RESULT: old"] })], get: [old("working"), old("completed", { outputs: ["one", "two"], note: "RESULT: both" })] },
  fails: { send: [task("failed", { note: "disk\n full\n\nLog:\n..." }), task("failed", { outputs: ["line 1\nout of memory\n\n"] })] },
  rejects: { send: [task("rejected", { note: "not my job" }), task("canceled")] },
  login: { send: [task("auth-required", { note: "log in at x" })], cancel: task("canceled") },
  fault: { send: [new Fault(-32603, "bo\nom"), new Fault(-32602, "too long")] },
  picky: { send: [new Fault(-32602, "unknown context"), task("completed", { outputs: ["RESULT: mine"] }), message("again")] },
  html: { send: [new Raw(200, "<html>"), new Raw(503, "{}")] },
  leaves: { send: [new Raw(), new Raw(302, "", { Location: "/x" })] },
  forgets: { send: [WORKING], get: [new Fault(-32001, "Task not found")] },
  parts: { send: [task("completed", { outputs: [[PNG, { data: { n: [1.0, null], "2": "x", "1": "\u6d3e" } }, { text: "end" }], WORDS] }), task("completed", { outputs: [WORDS], note: "RESULT: 3 of 40 fail" })] },
  long: { send: [task("completed", { outputs: [`${"\u00e9".repeat(1_100_000)}\nRESULT: ${"x".repeat(5000)}`] }), task("failed", { note: "x".repeat(1000) })] },
  deep: { send: [task("completed", { outputs: [[{ data: DEEP }], [{ data: DEEP }, { text: "RESULT: x" }]] }), task("failed", { outputs: [[{ data: DEEP }]] })] },
  history: { send: [task("completed", { history: [message("one"), { role: "ROLE_USER", parts: [{ text: "?" }] }, message("two\nRESULT: 2")] }), task("completed")] },
  tenant: { card: interfaces({ tenant: "team-7", url: "https://elsewhere.example/a/rpc?x=1" }), send: [WORKING, message("x")], get: [task("completed", { outputs: ["x"] })] },
  secret: { more: { token_env: "FAR_TOKEN" }, send: [task("completed", { outputs: [`you sent ${TOKEN}\nRESULT: ${TOKEN}`] }), new Fault(-32603, `no ${TOKEN}`)] },
  path: { more: { path: "agents/x?v=1" }, send: [message("found")] },
  // The time is up before the first question for its task.
  brief: { more: { timeout: 1 }, send: [task("working", { note: "still" })], cancel: task("canceled") },
  silent: { more: { timeout: 1 }, send: [holds] },
};

/** Two of each: an agent for paihuo.py, and one for the new version. */
async function agents(t: TestContext, pair: Pair, all: Readonly<Record<string, Agent>>) {
  const twins = new Map<string, readonly [Far, Far]>();
  const rows: [object[], object[]] = [[], []];
  for (const [name, { version = "1.0", card, send = [], get = [], cancel, list, more = {} }] of Object.entries(all)) {
    const { path = "", ...fields } = more;
    const both = await Promise.all(rows.map(async (row) => {
      const far = await Far.listening(t, { version });
      if (card !== undefined) far.cards.set(CARD, card);
      const [found] = [...far.cards.values()];
      if (path !== "" && found !== undefined) far.cards = new Map([[`/agents/x${CARD}?v=1`, found]]);
      if (send.length > 0) far.script("SendMessage", ...send);
      if (get.length > 0) far.script("GetTask", ...get);
      if (cancel !== undefined) far.script("CancelTask", cancel);
      if (list !== undefined) far.script("ListTasks", list);
      row.push({ name, url: far.url + path, ...fields });
      return far;
    }));
    twins.set(name, both as [Far, Far]);
  }
  const begin = async (turned = false): Promise<void> => {
    pair.write("a2a-targets.json", ...rows);
    await pair.begin(turned);
    for (const [name, [one, two]] of twins) pair.call(`far-${name}`, `127.0.0.1:${one.port}`, `127.0.0.1:${two.port}`);
  };
  /** What both have asked their agents has to be the same. How often they ask for a task depends on the time, so after a message only the first of these questions counts. */
  const compare = (): void => {
    for (const [name, both] of twins) {
      const [python, here] = ([0, 1] as const).map((n) => {
        const heard = both[n].heard.map(({ method, path, headers, body }) => {
          const { accept, authorization, "a2a-version": version, "content-type": type, "user-agent": from, host } = headers;
          return pair.plain(n, JSON.stringify({ method, path, accept, authorization, version, type, from, host, body: body.replace(/("id": )"[^"]*", ("method")/, "$1$2").replace(/"messageId": "[^"]*"/, "") }));
        });
        const lastSend = (at: number): number => heard.findLastIndex((one, n) => n < at && /SendMessage|message\/send/.test(one));
        return heard.filter((one, at) => !/GetTask|tasks\/get/.test(one) || !heard.slice(lastSend(at) + 1, at).includes(one));
      });
      assert.deepEqual(here, python, name);
      assert.ok((here?.length ?? 0) > 0, name);
    }
  };
  return { twins, begin, compare };
}

test("tasks, and all that can become of them", async (t) => {
  const pair = new Pair(t, {});
  const { begin, compare } = await agents(t, pair, QUICK);
  await begin();
  const names = Object.keys(QUICK);
  for (let at = 0; at < names.length; at += 4) {
    const some = names.slice(at, at + 4);
    for (const name of some) await pair.start(name, `a2a:${name}`, `派活 "$HOME" \\ ${name}`, { run: "all", report: name === "plain", model: "m", folder: "relative" });
    for (const name of some) await pair.over(name);
    for (const name of some) assert.equal(await pair.ask("POST", "/send", { sid: `$${name}`, text: "RESULT: next" }), 200, name);
    for (const name of some) await pair.over(name);
  }
  for (const path of ["/targets", "/health", "/pending", "/wait?run=all&timeout=1", "/wait?run=all&summary=1&timeout=1"]) await pair.ask("GET", path);
  for (const name of ["plain", "fails"]) for (const path of ["/stop", "/archive"]) assert.equal(await pair.ask("POST", path, { sid: `$${name}` }), 200);
  for (const [name, path] of [["plain", "/send"], ["works", "/resume"], ["works", "/restart"]] as const) await pair.ask("POST", path, { sid: `$${name}`, text: "x" });
  await pair.compareFiles();
  compare();
  await pair.end();
});

test("requests that start nothing", async (t) => {
  const pair = new Pair(t, {});
  const cards = {
    none: new Raw(404), list: ["x"] as object, html: new Raw(200, "<html>"), broken: new Raw(500), locked: new Raw(401), moved: new Raw(302, "", { Location: "/" }), empty: {},
    grpc: { url: "/", preferredTransport: "GRPC", additionalInterfaces: [{ url: "/", transport: "HTTP+JSON" }] }, future: interfaces({ protocolVersion: "2.0" }), bad: interfaces({ url: "/a b" }),
    echo: interfaces({ protocolBinding: `Bearer ${TOKEN}` }), large: new Raw(200, " ".repeat(1_000_001)),
  };
  const all = Object.fromEntries(Object.entries(cards).map(([name, card]) => [name, { card, more: { token_env: "FAR_TOKEN" } }]));
  const { begin, compare, twins } = await agents(t, pair, { ...all, away: {} });
  for (const far of twins.get("away") ?? []) far.close();
  twins.delete("away");
  await begin();
  for (const name of [...Object.keys(cards), "away"]) assert.equal(await pair.ask("POST", "/start", { target: `a2a:${name}`, text: "x", run: "r" }), 502, name);
  for (const target of ["a2a:", "a2a", "a2a: none", "A2A:none", "a2a:nope", "a2a:none/"]) await pair.ask("POST", "/start", { target, text: "x", run: "r" });
  const [url, token_file] = ["http://127.0.0.1:1/", "far.token"];
  for (const [row, status] of [
    [{ token_env: "NOT_SET" }, 502], [{ token_file }, 502], [{ token_file: "logs/../x\0y" }, 502], [{ url: "http://10.1.2.3/", token_env: "FAR_TOKEN" }, 502],
    [{ url: "https://box.invalid/", token_file: "api-key.txt" }, 502], [{ token: "x" }, 400], [{ token_env: "A", token_file }, 400], [{ timeout: 0 }, 400], [{ url: "ftp://x" }, 400],
  ] as const) {
    const rows = [{ name: "far", url, ...row }];
    pair.write("a2a-targets.json", rows, rows);
    assert.equal(await pair.ask("POST", "/start", { target: "a2a:far", text: "x" }), status, JSON.stringify(row));
    await pair.ask("GET", "/targets");
  }
  for (const sid of ["a2a-nope", "a2a-", "a2a"]) for (const path of ["/send", "/stop", "/archive"]) await pair.ask("POST", path, { sid, text: "x" });
  await pair.compareFiles();
  compare();
  await pair.end();
});

test("questions, stops, places and the end", async (t) => {
  const pair = new Pair(t, {});
  const asks = task("input-required", { note: "Which branch?", outputs: ["draft"] });
  const [done, canceled] = [task("completed", { outputs: ["RESULT: merged"] }), task("canceled")];
  const busy = { send: [WORKING], get: [task("working", { outputs: ["half\n"] })] };
  const { begin, compare, twins } = await agents(t, pair, {
    answered: { send: [asks, WORKING, done, message("more")], get: [done] },
    away: { send: [asks, new Raw(503), new Raw(401), done] },
    lost: { send: [asks, new Raw(500), message("a new task")] },
    withdrawn: { send: [asks], cancel: canceled },
    archived: { send: [asks], cancel: new Fault(-32002, "no") },
    polite: { ...busy, cancel: canceled },
    stubborn: { ...busy, cancel: new Fault(-32002, "no") },
    held: { send: [holds], cancel: canceled, list: async ({ contextId }) => ({ tasks: [task("working", { id: "mine", contextId }), task("working", { contextId: "other" })] }) },
    mute: { version: "0.3", send: [holds] },
    idle: { send: [message("x")] },
  });
  await begin();
  const post = async (path: string, name: string, status = 200): Promise<void> => assert.equal(await pair.ask("POST", path, { sid: `$${name}`, text: "x" }), status, `${path} ${name}`);
  for (const name of ["answered", "away", "lost", "withdrawn"]) await pair.start(name, `a2a:${name}`);
  for (const name of ["answered", "away", "lost", "withdrawn"]) await pair.over(name);
  await pair.start("archived", "a2a:archived");
  await pair.over("archived");
  await pair.ask("GET", "/pending");
  for (const name of ["answered", "away", "away", "away", "lost", "lost", "answered"]) {
    await post("/send", name);
    await pair.over(name);
    await pair.ask("GET", "/pending");
  }
  await post("/stop", "withdrawn");
  await post("/archive", "archived");
  for (const name of ["withdrawn", "archived"]) {
    await pair.over(name);
    await post("/send", name, 410);
    await post("/stop", name);
  }
  await pair.start("idle", "a2a:idle");
  await pair.over("idle");
  const running = ["polite", "stubborn", "held", "mute"];
  for (const name of running) await pair.start(name, `a2a:${name}`);
  for (const name of ["polite", "stubborn"]) await pair.said(name);
  for (const name of ["held", "mute"]) await until(`${name} has the message`, () => (twins.get(name) ?? []).every((far) => far.messages().length === 1));
  await post("/send", "polite", 409);
  await post("/send", "idle", 429);
  assert.equal(await pair.ask("POST", "/start", { target: "a2a:idle", text: "x" }), 429);
  await Promise.all(running.map((name) => post(name === "stubborn" ? "/archive" : "/stop", name)));
  for (const name of running) {
    await pair.over(name);
    await post("/send", name, 410);
  }
  // At the end one runs, one waits for an answer, and one has nothing to do.
  await pair.start("last", "a2a:stubborn");
  await pair.said("last");
  await pair.end();
  await pair.compareFiles();
  await begin();
  for (const path of ["/sessions", "/pending"]) await pair.ask("GET", path);
  compare();
  await pair.end();
});

test("conversations go on after every end, also under the other version", async (t) => {
  const pair = new Pair(t, {});
  const [asks, done] = [task("input-required", { note: "Which?" }), task("completed", { outputs: ["RESULT: done"] })];
  const { begin, compare, twins } = await agents(t, pair, {
    talks: { send: [task("completed", { contextId: "its-own", outputs: ["RESULT: one"] }), done] },
    old: { version: "0.3", send: [old("completed", { outputs: ["RESULT: one"] })] },
    asks: { send: [asks, asks, asks, done] },
    works: { send: [task("working", { contextId: "its-own" })], get: [WORKING] },
  });
  const names = ["talks", "old", "asks"];
  await begin();
  for (const name of names) {
    await pair.start(name, `a2a:${name}`);
    await pair.over(name);
  }
  for (const [turned, signal] of [[true, "SIGTERM"], [false, "SIGKILL"]] as const) {
    await pair.end(signal);
    await begin(turned);
    await pair.ask("GET", "/sessions");
    for (const name of names) {
      assert.equal(await pair.ask("POST", "/send", { sid: `$${name}`, text: "again" }), 200, name);
      await pair.over(name);
    }
    await pair.compareFiles();
  }
  // Cut off in the middle, and then the other version goes on.
  await pair.start("works", "a2a:works");
  await until("its task is asked for", () => (twins.get("works") ?? []).every((far) => far.calls("GetTask").length > 0));
  await pair.end("SIGKILL");
  await begin(true);
  await pair.over("works");
  for (const far of twins.get("works") ?? []) far.script("SendMessage", done);
  assert.equal(await pair.ask("POST", "/send", { sid: "$works", text: "last" }), 200);
  await pair.over("works");
  for (const name of ["works", "asks"]) await pair.ask("POST", "/archive", { sid: `$${name}` });
  await pair.compareFiles();
  compare();
  await pair.end();
});

test("several tasks in one call", async (t) => {
  const pair = new Pair(t, {});
  const done = (n: number): object => task("completed", { outputs: [`RESULT: ${n}`] });
  const { begin, compare } = await agents(t, pair, {
    many: { send: [1, 2, 3, 4, 5].map(done) }, asks: { send: [task("input-required", { note: "Which?" })] }, fails: { send: [task("failed", { note: "no" })] },
    slow: { send: [holds], list: async ({ contextId }) => ({ tasks: [task("working", { contextId })] }), cancel: task("canceled") }, none: { card: new Raw(404) },
  });
  await begin();
  const targets = ["a2a:many", "a2a:asks", "cli:echo", "a2a:none", "a2a:many", "a2a:slow", "a2a:fails", "a2a:nope"];
  const tasks = targets.map((target) => ({ target, ...(target === "a2a:slow" ? { timeout: 1 } : {}) }));
  assert.equal(await pair.ask("POST", "/start", { run: "b", text: "RESULT: x", folder: pair.project, max_concurrent: 1, wait: true, timeout: 30, tasks }, "b"), 200);
  for (const path of ["/wait?run=b&timeout=1", "/sessions", "/pending"]) await pair.ask("GET", path);
  await pair.ask("POST", "/send", { sid: "$b-t1", text: "two" });
  await pair.over("b-t1");
  await pair.compareFiles();
  compare();
  await pair.end();
});
