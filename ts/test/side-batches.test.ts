/** paihuo.py and the new version side by side, with several tasks in one call. See side-cli.test.ts. */

import assert from "node:assert/strict";
import { test } from "node:test";

import { Pair } from "./side-cli-help.ts";

/** One after the other, so both begin them in the same order also in registry.json. */
const ONE_BY_ONE = { max_concurrent: 1, wait: true, timeout: 19 };

test("all that can become of a task in a batch", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  const batch = (name: string, body: object): Promise<number> => pair.ask("POST", "/start", { run: name, ...ONE_BY_ONE, ...body }, name);
  assert.equal(await batch("ends", {
    ...{ text: "-派活 \u{1f600} $HOME", report: true, model: "m", effort: "high" },
    tasks: ["echo", "fail", "silent", "half", "dies", "none", "field", "names", "bad"].map((name) => ({ target: `cli:${name}` })),
  }), 200);
  assert.equal(await batch("refused", {
    text: "x",
    tasks: [
      ...["cli:nope", "acp:nope", "a2a:nope", "grokbot:x", "claude", "box/cli:x", "x:y", " cli:echo "].map((target) => ({ target })),
      ...["relative", "/", "~/x", `${pair.project}/nope`, pair.project].map((folder) => ({ target: "cli:where", folder })),
    ],
  }), 200);
  assert.equal(await batch("times", {
    ...{ text: "c", task_timeout: 15 },
    tasks: [
      { target: "cli:hangs", id: "ours", timeout: 1 }, { target: "cli:talks", text: "hang", id: "t1", timeout: 1 },
      { target: "cli:talks", text: "quick", report: "yes" }, { target: "cli:stubborn", model: "m", timeout: 1 },
      { target: "cli:brief" }, { target: "cli:echo", text: "x".repeat(400), id: "派活" },
    ],
  }), 200);
  const names = ["ends", "refused", "times"];
  for (const name of names) {
    for (const more of ["", "&summary=0", "&summary=yes"]) assert.equal(await pair.ask("GET", `/wait?run=${name}&timeout=1${more}`), 200);
    assert.equal(await batch(name, { tasks: [{ target: "cli:nope", text: "x" }] }), 409);
  }
  // Later a conversation goes on, and the batch still tells of the turn that was its own.
  for (const task of ["t1", "t2"]) {
    assert.equal(await pair.ask("POST", "/send", { sid: `$times-${task}`, text: "more" }), 200);
    await pair.over(`times-${task}`);
  }
  await pair.ask("POST", "/archive", { sid: "$ends-t1" });
  for (const path of ["/wait?run=times", "/wait?run=ends", "/sessions"]) await pair.ask("GET", path);
  await pair.compareFiles();

  // The same as a tool.
  const tool = (name: string, args: object): object => ({ jsonrpc: "2.0", id: 1, method: "tools/call", params: { name, arguments: args } });
  const tasks = [{ target: "cli:echo", text: "one" }, { target: "cli:nope" }, { target: "cli:fail" }];
  await pair.ask("POST", "/mcp", tool("start", { ...ONE_BY_ONE, run: "tool", text: "x", tasks }));
  await pair.ask("POST", "/mcp", tool("start", { ...ONE_BY_ONE, text: "x", tasks: [{ target: "cli:nope" }, { target: "cli:nope", id: "" }] }));
  for (const summary of [null, false]) await pair.ask("POST", "/mcp", tool("wait", { run: "tool", timeout: 1, summary }));

  // Afterwards a label stands for the sessions that have begun. Each folder goes to the other version.
  await pair.end("SIGKILL");
  await pair.begin(true);
  for (const name of names) for (const more of ["", "&summary=1"]) await pair.ask("GET", `/wait?run=${name}&timeout=1${more}`);
  assert.equal(await batch("times", { tasks: [{ target: "cli:nope", text: "x" }] }), 409);
  await pair.compareFiles();
  await pair.end();
});

test("more tasks than places", async (t) => {
  const pair = new Pair(t, {});
  await pair.begin();
  const some = (count: number, target: string) => Array.from({ length: count }, (_, n) => ({ target, text: `n-${n}` }));
  assert.equal(await pair.ask("POST", "/start", { tasks: some(9, "cli:echo"), max_concurrent: 16, wait: true, timeout: 19 }), 200);
  for (const name of ["one", "two", "three", "four"]) await pair.start(name, "cli:hangs");
  const tasks = [{ target: "cli:echo" }, { target: "cli:nope" }, { target: "cli:echo", folder: "relative" }];
  assert.equal(await pair.ask("POST", "/start", { run: "late", text: "x", task_timeout: 1, tasks, wait: true, timeout: 10 }), 200);
  assert.equal(await pair.ask("POST", "/start", { run: "waits", text: "x", tasks, wait: true, timeout: 2 }), 200);
  await pair.ask("POST", "/stop", { sid: "$two" });
  assert.equal(await pair.ask("GET", "/wait?run=waits&timeout=10"), 200);
  await pair.end();
});

test("the end of paihuo in the middle of a batch", async (t) => {
  const pair = new Pair(t, {});
  for (const signal of ["SIGTERM", "SIGKILL"] as const) {
    await pair.begin();
    const tasks = [{ target: "cli:echo", text: "x" }, { target: "cli:talks", text: "hang" }, { target: "cli:echo", text: "x" }];
    const run = `cut-${signal}`;
    assert.equal(await pair.ask("POST", "/start", { run, tasks, max_concurrent: 1, wait: true, timeout: 3 }, run), 200);
    await pair.said(`${run}-t2`);
    await pair.end(signal);
    await pair.begin();
    for (const more of ["", "&summary=1"]) await pair.ask("GET", `/wait?run=${run}&timeout=1${more}`);
    assert.equal(await pair.ask("POST", "/start", { run, tasks: [{ target: "cli:nope", text: "x" }] }), 409);
    await pair.compareFiles();
    await pair.end();
    if (signal === "SIGKILL") await pair.endAgents();
  }
});
