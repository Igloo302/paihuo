/** paihuo.py and the new version side by side, for A2A clients. See side-cli.test.ts. */

import assert from "node:assert/strict";
import { test } from "node:test";

import { until } from "./help.ts";
import { Pair, python } from "./side-cli-help.ts";

/** Goes on until it is ended, and says how many messages it has had. */
const TURNS = (script: string): string => `open; n=1; while :; do t=\${line#*'"text": "'}; t=\${t%'"}]}}'}; ${script}; n=$((n+1)); hear; done`;
/** Those that come to an end in each turn, whatever that is. */
const QUICK = {
  echo: TURNS('say "$n $t\\n"; over'),
  ok: TURNS('say "I look.\\nRESULT: ok $n"; over'),
  silent: TURNS('[ $n = 1 ] || say "two"; over'),
  refusal: TURNS('say "I will not do that.\\n"; over refusal'),
  error: TURNS('if [ $n = 1 ]; then error -32603 "rate\\n limited"; else say "RESULT: ok"; over; fi'),
  dies: 'open; say "half"; exit 5',
  "gives-up": TURNS('say "RESULT: ok"; over cancelled'),
  long: `open; send '{"method": "session/update", "params": {"sessionId": "s", "update": {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "'"$(yes '\u{1f600} \u6d3b' | head -n 40000 | tr '\\n' ' ')"'RESULT: long"}}}}'; over; hear`,
};
const COMMANDS = "echo silent fail json field talks none".split(" ");
/** One that ends its turn when it is asked to, one that does not care, and some that do not even begin. */
const OTHERS = {
  polite: 'open; mine=$id; hear; say "stopped early\\n"; id=$mine; over cancelled; hear',
  deaf: "open; nap",
  where: TURNS('say "$PWD"; over'),
  // It reads the first message: paihuo.py has other words if nobody does, and that is a matter of chance.
  crash: 'hear; echo "missing credentials" >&2; exit 3',
  v2: "hear; result '{\"protocolVersion\": 2}'; nap",
};
const NONE = { name: "none", cmd: "/nonexistent/agent", permission: "work" };
const JSON_TEXT = '{"out": {"text": "RESULT: \\u6d3e"}}';

const message = (text: string, more: object = {}): object => ({ message: { messageId: "m", role: "ROLE_USER", parts: [{ text }], ...more } });

/** Asks for one method of A2A. "$name" stands for the task in the answer to which the test has given this name. */
function rpc(pair: Pair, target: string, method: string, params: object, name = ""): Promise<number> {
  return pair.ask("POST", `/a2a/${target}/`, { jsonrpc: "2.0", id: 1, method, params }, name);
}

/** Each version gives tasks to itself and to the other one. In which order these get into the registry depends on the moment, so only the answers count. */
async function eachAsAgent(pair: Pair): Promise<void> {
  const agents = ["acp:echo", "acp:ok", "acp:refusal", "cli:fail", "acp:polite"];
  const rows = (self: 0 | 1, other: 0 | 1): object[] => Object.entries({ self, other }).flatMap(([way, n]) => {
    const { url, keyFile } = pair.address(n);
    return agents.map((agent) => ({ name: `${way}-${agent.slice(4)}`, url: `${url}/a2a/${agent}/`, token_file: keyFile }));
  });
  pair.write("a2a-targets.json", rows(0, 1), rows(1, 0));
  for (const way of ["self", "other"]) {
    const some = agents.slice(0, 4).map((agent) => `${way}-${agent.slice(4)}`);
    for (const name of some) await pair.start(name, `a2a:${name}`, `RESULT: \u{1f600} ${name}`);
    for (const name of some) await pair.over(name);
    for (const name of [`${way}-ok`, `${way}-refusal`]) {
      assert.equal(await pair.ask("POST", "/send", { sid: `$${name}`, text: "more" }), 200);
      await pair.over(name);
    }
    await pair.start("stopped", `a2a:${way}-polite`);
    await until("the agent has the message", async () => (await pair.bodies("POST", "/a2a/acp:polite", '{"jsonrpc": "2.0", "id": 1, "method": "ListTasks", "params": {"status": "TASK_STATE_WORKING"}}')).every((body) => body.includes("WORKING")));
    assert.equal(await pair.ask("POST", "/stop", { sid: "$stopped" }), 200);
    await pair.over("stopped");
    await rpc(pair, "acp:polite", "ListTasks", { includeArtifacts: true });
  }
}

test("tasks in both forms, all that can become of them, and each version as the agent of the other one", async (t) => {
  const pair = new Pair(t, {});
  pair.speak({ ...QUICK, ...OTHERS });
  await pair.begin();
  for (const target of [...Object.keys(QUICK).map((name) => `acp:${name}`), ...COMMANDS.map((name) => `cli:${name}`)]) {
    const text = target === "cli:json" ? JSON_TEXT : `派活 "$HOME" \\ ${target}`;
    await rpc(pair, target, "SendMessage", message(text, { contextId: "c" }), "one");
    await rpc(pair, target, "message/send", message("RESULT: next", { contextId: "c", role: "user" }), "two");
    for (const name of ["one", "two"]) for (const method of ["GetTask", "tasks/get", "CancelTask"]) await rpc(pair, target, method, { id: `$${name}` });
    await rpc(pair, target, "ListTasks", { includeArtifacts: true });
  }
  // Else the agents of this test would not do what it is for.
  for (const [name, words] of [["ok", "RESULT: ok 2"], ["error", "FAIL acp error -32603: rate"], ["dies", "exit code 5"], ["gives-up", "TASK_STATE_CANCELED"], ["long", " characters were cut]"]] as const) {
    const [theirs = "", ours = ""] = await pair.bodies("POST", `/a2a/acp:${name}`, '{"jsonrpc": "2.0", "id": 1, "method": "ListTasks", "params": {"includeArtifacts": true}}');
    assert.ok(theirs.includes(words) && ours.includes(words), `${name}: ${theirs.slice(0, 500)}`);
  }
  for (const path of ["/sessions", "/pending"]) await pair.ask("GET", path);
  await pair.compareFiles();
  await eachAsAgent(pair);
  await pair.end();
});

test("contexts, options, stops and the end", async (t) => {
  const pair = new Pair(t, {});
  pair.speak({ ...QUICK, ...OTHERS }, [NONE]);
  await pair.begin();
  const now = { configuration: { returnImmediately: true } };
  const begin = (target: string, name: string, more: object = {}): Promise<number> => rpc(pair, target, "SendMessage", { ...message("x", { contextId: name }), ...now, ...more }, name);
  // One task at a time in a context, and those that run can be ended.
  for (const [target, name] of [["acp:polite", "polite"], ["acp:deaf", "deaf"], ["cli:hangs", "up"]] as const) {
    await begin(target, name);
    await rpc(pair, target, "SendMessage", message("y", { contextId: name }));
    await rpc(pair, target, "SendMessage", message("y", { taskId: `$${name}` }));
    if (target === "cli:hangs") await pair.said(name);
    await rpc(pair, target, "tasks/cancel", { id: `$${name}` });
    await rpc(pair, target, "GetTask", { id: `$${name}` });
    await rpc(pair, target, "CancelTask", { id: `$${name}` });
  }
  await rpc(pair, "acp:ok", "SendMessage", message("x", { contextId: "polite" })); // Another agent, another conversation.
  await rpc(pair, "cli:echo", "SendMessage", message("x", { contextId: "e" }));
  await rpc(pair, "cli:echo", "SendMessage", message("x", { contextId: "e" }), "forgets");
  for (const fields of [{}, { contextId: "e" }, { contextId: "other" }]) await rpc(pair, "cli:echo", "SendMessage", message("x", { taskId: "$forgets", ...fields }));
  // Somebody else goes on with it by its sid, ends it and hides it.
  await rpc(pair, "acp:echo", "SendMessage", message("one", { contextId: "shared" }), "shared");
  assert.equal(await pair.ask("POST", "/send", { sid: "$shared", text: "two" }), 200);
  await pair.over("shared");
  await rpc(pair, "acp:echo", "SendMessage", message("three", { contextId: "shared" }));
  await pair.ask("POST", "/stop", { sid: "$shared" });
  await rpc(pair, "acp:echo", "SendMessage", message("four", { contextId: "shared" }), "hidden");
  await pair.ask("POST", "/archive", { sid: "$hidden" });
  await rpc(pair, "acp:echo", "ListTasks", {});
  await rpc(pair, "acp:echo", "GetTask", { id: "$hidden" });
  const own = (fields: object): object => ({ ...message("hello"), metadata: { paihuo: fields } });
  for (const target of ["acp:where", "cli:where"]) {
    await rpc(pair, target, "SendMessage", own({ folder: pair.project, run: " nightly ", report: true }));
    for (const folder of ["/", "~", `${pair.project}/nope`]) await rpc(pair, target, "SendMessage", own({ folder }));
  }
  await pair.ask("GET", "/wait?run=nightly&summary=1&timeout=1");
  for (const name of ["crash", "v2", "none"]) await rpc(pair, `acp:${name}`, "SendMessage", message("x", { contextId: "c" }));
  // Idle ones make room for others; those that run do not.
  for (const [target, names] of [["acp:deaf", ["a", "b", "c", "d"]], ["cli:quiet", ["e", "f", "g", "h"]]] as const) {
    for (const name of names) await begin(target, name);
    await rpc(pair, target, "SendMessage", message("x", { contextId: "one-too-many" }));
    await pair.ask("POST", "/start", { target, text: "x" });
  }
  for (const name of ["a", "e"]) await pair.ask("POST", "/stop", { sid: `$${name}` });
  await pair.compareFiles();
  // Whoever still waits at the end is told how it has ended.
  const waits = [rpc(pair, "acp:deaf", "SendMessage", message("x", { contextId: "waits" })), rpc(pair, "cli:quiet", "message/send", message("x", { contextId: "waits" }))];
  for (const target of ["acp:deaf", "cli:quiet"]) {
    await until("both wait", async () => (await pair.bodies("POST", `/a2a/${target}`, JSON.stringify({ jsonrpc: "2.0", id: 1, method: "ListTasks", params: { contextId: "waits" } }))).every((body) => body.includes("WORKING")));
  }
  await pair.end();
  assert.deepEqual(await Promise.all(waits), [200, 200]);
});

test("conversations go on under the other version", async (t) => {
  const pair = new Pair(t, {});
  pair.speak({ ...QUICK, ...OTHERS }, [{ name: "ways-resume", ...python("stub_acp_memory", "./memory", "resume") }]);
  await pair.begin();
  const targets = ["acp:ways-resume", "acp:ok", "cli:ours"];
  for (const target of targets) for (const text of ["one", "two"]) await rpc(pair, target, "SendMessage", message(text, { contextId: "c" }));
  await rpc(pair, "acp:deaf", "SendMessage", { ...message("x", { contextId: "cut-off" }), configuration: { returnImmediately: true } }, "cut");
  for (const [turned, signal] of [[true, "SIGKILL"], [false, "SIGTERM"]] as const) {
    await pair.end(signal);
    await pair.begin(turned);
    await rpc(pair, "acp:deaf", "GetTask", { id: "$cut" });
    for (const target of targets) {
      await rpc(pair, target, "ListTasks", { includeArtifacts: true });
      await rpc(pair, target, "SendMessage", message("again", { contextId: "c" }));
    }
    await pair.compareFiles();
  }
  await pair.end();
});
