import assert from "node:assert/strict";
import { describe, test } from "node:test";

import type { Core, IslandQuestion } from "../src/core/core.ts";
import { MCP_TOOLS } from "../src/ingress/mcp-tools.ts";
import type { Reply } from "../src/ingress/reply.ts";
import { writeJson } from "../src/os/json.ts";
import { cliVectors, talker, writeTargets } from "./cli-help.ts";
import { httpVectors } from "./http-help.ts";
import { Box, said, writeNodes } from "./node-help.ts";
import { ENTRY, bodyOf, request, routesOf, served, spy } from "./route-help.ts";
import type { Ask } from "./route-help.ts";

const PING = '{"jsonrpc": "2.0", "id": 1, "method": "ping"}';

const call = (name: string, args = "{}"): string =>
  `{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "${name}", "arguments": ${args}}}`;

interface Told {
  readonly isError: boolean;
  readonly text: string;
}

/** What a tool says. */
function toldIn(reply: Reply): Told {
  assert.equal(reply.status, 200, String(reply.text));
  const { result } = bodyOf(reply) as { result: { content: { type: string; text: string }[]; isError: boolean } };
  assert.deepEqual([result.content.length, result.content[0]?.type], [1, "text"]);
  return { isError: result.isError, text: result.content[0]?.text ?? "" };
}

const tell = async (ask: Ask, name: string, args?: string): Promise<Told> => toldIn(await ask("POST", "/mcp", { body: call(name, args) }));

describe("/mcp", () => {
  test("lets no page of another site in", async (t) => {
    const ask = await served(t);
    const headers = { Origin: "http://evil.example", Host: "evil.example" };
    const error = { code: -32600, message: "Origin not allowed" };
    const refused = { status: 403, headers: {}, text: writeJson({ jsonrpc: "2.0", id: null, error }) };
    for (const method of ["GET", "POST", "DELETE"]) {
      assert.deepEqual(await ask(method, "/mcp", { headers, body: null }), refused, method);
    }
    assert.equal((await ask("GET", "/sessions", { headers })).status, 200); // The key protects the others.
    const own = { ...headers, Origin: "https://evil.example" };
    assert.equal((await ask("DELETE", "/mcp", { headers: own })).status, 204);
  });

  test("answers to GET and DELETE", async (t) => {
    const ask = await served(t);
    for (const path of ["/mcp", "/mcp/"]) {
      const text = '{"error": "SSE stream not supported on GET; use POST /mcp"}';
      assert.deepEqual(await ask("GET", path), { status: 405, headers: { Allow: "POST, DELETE" }, text });
      assert.deepEqual(await ask("DELETE", path), { status: 204, headers: {}, text: null });
    }
  });

  test("looks at the whole before it looks at a message", async (t) => {
    const ask = await served(t);
    const versions = `Unsupported MCP-Protocol-Version; supported: ${httpVectors.mcp_versions.join(", ")}`;
    const old = { "MCP-Protocol-Version": "1999-01-01" };
    for (const [body, headers, status, code, message] of [
      [null, {}, 413, -32600, "Body too large"],
      ["", {}, 400, -32700, "Empty or incomplete body"],
      ["{", {}, 400, -32700, "Parse error"],
      [Buffer.from([0xff]), old, 400, -32700, "Parse error"],
      ["[]", {}, 400, -32600, "Invalid Request"],
      ["5", {}, 400, -32600, "Invalid Request"],
      ["null", old, 400, -32600, versions],
      ["{}", old, 400, -32600, versions],
      ["[]", { "MCP-Protocol-Version": "" }, 400, -32600, versions],
    ] as const) {
      const answer = await ask("POST", "/mcp", { body, headers });
      assert.equal(answer.status, status, String(body));
      assert.deepEqual(bodyOf(answer), { jsonrpc: "2.0", id: null, error: { code, message } });
    }
    const [newest = "", oldest = ""] = [httpVectors.mcp_versions[0], httpVectors.mcp_versions.at(-1)];
    const hello = PING.replace("ping", "initialize");
    for (const [body, version] of [[hello, "1999-01-01"], [PING, oldest], [`[${PING}]`, newest]] as const) {
      const headers = { "MCP-Protocol-Version": version };
      assert.equal((await ask("POST", "/mcp/", { body, headers })).status, 200, body);
    }
  });
});

describe("a message", () => {
  test("gets an answer with its own id, whatever that is", async (t) => {
    const ask = await served(t);
    for (const id of ["1", '"a"', "12345678901234567890", "1.0", "null", "{\"2\": [], \"1\": 1e+22}", "false"]) {
      const { status, text } = await ask("POST", "/mcp", { body: `{"id": ${id}, "jsonrpc": "2.0", "method": "ping"}` });
      assert.deepEqual([status, text], [200, `{"jsonrpc": "2.0", "id": ${id}, "result": {}}`]);
    }
  });

  test("that wants none gets an empty one", async (t) => {
    const ask = await served(t);
    const nothing = { status: 202, headers: { "Content-Length": "0" }, text: null };
    const note = '{"jsonrpc": "2.0", "method": "notifications/initialized"}';
    const reply = '{"jsonrpc": "2.0", "id": 5, "result": {}}';
    for (const body of [note, reply, reply.replace("result", "error"), `[${note}, ${reply}]`]) {
      assert.deepEqual(await ask("POST", "/mcp", { body }), nothing, body);
    }
    assert.equal((await ask("POST", "/mcp", { body: `[${note}, ${PING}, ${reply}]` })).text, '[{"jsonrpc": "2.0", "id": 1, "result": {}}]');
  });

  test("that is wrong is refused in its own answer", async (t) => {
    const ask = await served(t);
    for (const [message, id, code, words] of [
      ["5", null, -32600, "Invalid Request"],
      ['{"id": 1, "method": "ping"}', null, -32600, "Invalid Request"],
      ['{"jsonrpc": 2.0, "id": 1, "method": "ping"}', null, -32600, "Invalid Request"],
      ['{"jsonrpc": "2.0", "id": 1}', 1, -32600, "Invalid Request"],
      ['{"jsonrpc": "2.0", "method": 5}', null, -32600, "Invalid Request"],
      ['{"jsonrpc": "2.0", "id": 1, "method": null, "result": 1}', 1, -32600, "Invalid Request"],
      ['{"jsonrpc": "2.0", "id": 1, "method": "nope\\ud83d"}', 1, -32601, "Method not found: nope\ufffd"],
      ['{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": []}', 1, -32602, "Invalid params"],
      ['{"jsonrpc": "2.0", "id": 1, "method": "tools/call"}', 1, -32602, "Tool name required"],
      ['{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": 5}}', 1, -32602, "Tool name required"],
      [call("nope", "[]"), 1, -32602, "arguments must be an object"],
      [call("nope", "null"), 1, -32602, "Unknown tool: nope"],
      [call("toString"), 1, -32602, "Unknown tool: toString"],
    ] as const) {
      const { status, text } = await ask("POST", "/mcp", { body: `[${message}]` });
      const failed = { jsonrpc: "2.0", id, error: { code, message: words } };
      assert.deepEqual([status, JSON.parse(text ?? "")], [200, [failed]], message);
    }
  });

  test("says hello in a version that both know", async (t) => {
    const ask = await served(t);
    for (const [params, version] of [
      ['{"protocolVersion": "2024-11-05"}', "2024-11-05"],
      ['{"protocolVersion": "2099-01-01"}', "2025-11-25"],
      ['{"protocolVersion": 5}', "2025-11-25"],
      ["[]", "2025-11-25"],
      ["null", "2025-11-25"],
    ]) {
      const body = PING.replace('"ping"', `"initialize", "params": ${params}`);
      const { result } = bodyOf(await ask("POST", "/mcp", { body }));
      const serverInfo = { name: "paihuo", version: httpVectors.version };
      assert.deepEqual(result, { protocolVersion: version, capabilities: { tools: { listChanged: false } }, serverInfo });
    }
  });

  test("that fails by a mistake of ours keeps the answers to the others", async () => {
    const said: string[] = [];
    const core = { sessions: () => Promise.reject(new Error("private detail")) } as unknown as Core;
    const handler = routesOf(core, (line) => void said.push(line));
    const { status, text } = await handler(request("POST", "/mcp", { body: `[${PING}, ${call("sessions")}, ${PING}]` }));
    const fine = { jsonrpc: "2.0", id: 1, result: {} };
    const failed = { jsonrpc: "2.0", id: 1, error: { code: -32603, message: "Internal error" } };
    assert.deepEqual([status, JSON.parse(text ?? "")], [200, [fine, failed, fine]]);
    assert.match(said.join("\n"), /^Error: private detail\n +at /);
  });

  test("is not carried out any more when the client has left during the one before it", async () => {
    const leave = new AbortController();
    const seen: string[] = [];
    const wait = ({ gone }: { gone: AbortSignal }): Promise<never> => {
      seen.push("wait");
      leave.abort(new Error("the client has gone"));
      return Promise.reject(gone.reason);
    };
    const archive = async (): Promise<never> => assert.fail("nobody has waited for the end of its turn");
    const handler = routesOf({ wait, archive } as unknown as Core);
    const body = `[${call("wait", '{"sid": "a"}')}, ${call("archive", '{"sid": "a"}')}]`;
    const asked = { ...request("POST", "/mcp", { body }), gone: leave.signal };
    await assert.rejects(handler(asked), { message: "the client has gone" });
    assert.deepEqual(seen, ["wait"]);
  });

  test("lets others in between, however many there are", async (t) => {
    const ask = await served(t);
    let others = 0;
    const timer = setInterval(() => (others += 1), 1);
    const { text } = await ask("POST", "/mcp", { body: `[${Array(3000).fill(call("sessions")).join(", ")}]` });
    clearInterval(timer);
    assert.equal((JSON.parse(text ?? "[]") as unknown[]).length, 3000);
    assert.ok(others > 3, `${others}`);
  });

  test("of which there are very many does not wait for others after each one", async (t) => {
    const ask = await served(t);
    let turns = 0;
    let isOver = false;
    const next = (): void => {
      turns += 1;
      if (!isOver) setImmediate(next);
    };
    setImmediate(next);
    const { text } = await ask("POST", "/mcp", { body: `[${Array(20_000).fill("5").join(", ")}]` });
    isOver = true;
    assert.equal((JSON.parse(text ?? "[]") as unknown[]).length, 20_000);
    assert.ok(turns < 5000, `${turns}`);
  });
});

describe("a tool", () => {
  test("is described as in the Python version", async (t) => {
    const ask = await served(t);
    const { result } = bodyOf(await ask("POST", "/mcp", { body: PING.replace("ping", "tools/list") }));
    // As text: a client may show the fields in their order.
    assert.equal(JSON.stringify(result), JSON.stringify({ tools: httpVectors.mcp_tools }));
    assert.deepEqual(MCP_TOOLS.map(({ name }) => name), httpVectors.mcp_tools.map(({ name }) => name));
  });

  test("says what its route says", async (t) => {
    const ask = await served(t, { "a2a-1": { ...ENTRY, target: "a2a:x", kind: "a2a", attention: "input-required" } });
    const same = async (name: string, args: string, method: string, target: string, body = ""): Promise<void> => {
      const route = bodyOf(await ask(method, target, { body })) as Record<string, string>;
      const { isError, text } = await tell(ask, name, args);
      const told = JSON.parse(text) as Record<string, unknown>;
      const isList = ["targets", "sessions", "pending"].includes(name);
      if (isError || !route["stdout"]) return assert.deepEqual(told, route, `${name} ${args}`);
      const { stdout, exit_code: _code, stderr, ...notes } = route;
      assert.equal(stderr, "");
      assert.deepEqual(told, { ...(JSON.parse(stdout) as object), ...notes }, name);
      assert.equal(told["island"], isList ? "missing" : undefined);
    };
    for (const name of ["targets", "sessions", "pending", "usage", "tasks", "health", "earlier", "inbox"]) {
      await same(name, "{}", "GET", `/${name}`);
    }
    await same("find", '{"q": "x"}', "GET", "/find?q=x");
    await same("find", '{"q": " "}', "GET", "/find?q=+");
    await same("show", '{"sid": " acp-1 ", "limit": 1, "offset": " 1 "}', "GET", "/show?sid=acp-1&limit=1&offset=1");
    await same("show", '{"sid": "acp-1", "extract": " result "}', "GET", "/show?sid=acp-1&extract=result");
    await same("show", '{"sid": "acp-none"}', "GET", "/show?sid=acp-none");
    await same("wait", '{"sid": "a2a-1", "timeout": 1}', "GET", "/wait?sid=a2a-1");
    await same("wait", '{"sids": ["acp-1", "a2a-1", "acp-none"]}', "GET", "/wait?sids=acp-1,a2a-1,acp-none");
    await same("wait", '{"sid": "acp-none"}', "GET", "/wait?sid=acp-none");
    for (const name of ["resume", "restart", "archive"]) {
      for (const sid of ["{}", '{"sid": 5}', '{"sid": "\\ud83d "}', '{"sid": "acp-none"}', '{"sid": " acp-1 "}']) {
        await same(name, sid, "POST", `/${name}`, sid);
      }
    }
  });

  test("tells whether something went wrong", async (t) => {
    const ask = await served(t, { "cli-1": { ...ENTRY, kind: "cli", activity: "failed", result: "FAIL no" } });
    for (const [name, args, isError] of [
      ["sessions", "{}", false],
      ["health", "{}", false],
      ["usage", "{}", true], // Vibe Island is not there.
      ["wait", '{"sid": "cli-1"}', false], // The turn has failed, but not the question.
      ["wait", '{"sids": ["none"]}', false],
      ["wait", "{}", true],
      ["wait", '{"run": "none"}', true],
      ["show", '{"sid": "cli-1"}', false],
      ["show", "{}", true],
    ] as const) assert.equal((await tell(ask, name, args)).isError, isError, `${name} ${args}`);
  });

  test("lists our own sessions also if Vibe Island has failed", async () => {
    // As it will be when there is a bridge to it.
    const failed = { exit_code: 3, stdout: '{"sessions": [1]}', stderr: "no", island: "error" };
    const answer = async () => ({ status: 200, body: failed });
    const handler = routesOf({ sessions: answer, island: answer } as unknown as Core);
    const said = async (name: string): Promise<unknown[]> => {
      const { isError, text } = toldIn(await handler(request("POST", "/mcp", { body: call(name) })));
      return [isError, JSON.parse(text)];
    };
    assert.deepEqual(await said("sessions"), [false, { sessions: [1], stderr: "no", island: "error" }]);
    assert.deepEqual(await said("usage"), [true, failed]);
  });

  test("starts a task, goes on with it and ends it, and what these say is told as it is", async (t) => {
    const ask = await served(t);
    writeTargets(ask.folder, [talker("talks", 'echo "$1 $3"')]);
    const done = { exit_code: 0, stdout: "", stderr: "" };
    const told = async (name: string, args: object): Promise<[boolean, Record<string, unknown>]> => {
      const { isError, text } = await tell(ask, name, JSON.stringify(args));
      return [isError, JSON.parse(text) as Record<string, unknown>];
    };
    const [isError, { sid, ...more }] = await told("start", { target: "cli:talks", text: "one", run: " r ", model: "m" });
    assert.deepEqual([isError, more], [false, { ...done, stdout: `{"sid": "${sid}"}`, run: "r", ignored: ["model"] }]);
    assert.equal((await told("wait", { sid }))[1]["activity"], "done");
    assert.deepEqual(await told("send", { sid, text: "two" }), [false, { ...done, sid }]);
    assert.equal((await told("wait", { sids: [sid] }))[1]["timed_out"], false);
    assert.equal((await told("show", { sid, extract: "result" }))[1]["result"], "--resume two");
    const note = cliVectors.words.SESSION_STAYS;
    assert.deepEqual(await told("stop", { sid }), [false, { ...done, note }]);
    const [, batch] = await told("start", { wait: true, tasks: [{ target: "cli:talks", text: "three" }] });
    const { sessions, summary } = batch as { sessions: Record<string, unknown>[]; summary: string };
    assert.deepEqual([sessions[0]?.["id"], sessions[0]?.["result"], summary], ["t1", "--new three", "1/1 ok\n- [ok] t1 (cli:talks): --new three"]);
    // A refusal is an error of the tool, in the words of the route.
    for (const [name, args] of [["start", { target: "cli:none", text: "x" }], ["start", {}], ["send", { sid: "cli-none", text: "x" }], ["stop", {}]] as const) {
      const route = await ask("POST", `/${name}`, { body: JSON.stringify(args) });
      assert.deepEqual([route.status >= 400, await tell(ask, name, JSON.stringify(args))], [true, { isError: true, text: route.text }]);
    }
  });

  test("looks at a wrong extract before it looks for the session", async (t) => {
    // Python has no other order for the two, but for a session on a node.
    const ask = await served(t, { "box/cli-1": { target: "box/cli:x", node: "box" } });
    const wrong = { isError: true, text: '{"error": "extract must be result"}' };
    for (const [sid, extract] of [["acp-none", '"all"'], ["acp-1", '"all"'], ["none", '"all"'], ["box/cli-1", "5"]] as const) {
      assert.deepEqual(await tell(ask, "show", `{"sid": "${sid}", "extract": ${extract}}`), wrong, sid);
    }
    const gone = { isError: true, text: '{"error": "node is gone"}' };
    assert.deepEqual(await tell(ask, "show", '{"sid": "box/cli-1", "extract": "all"}'), gone);
    assert.equal((await tell(ask, "show", '{"sid": "acp-1", "extract": " "}')).isError, false);
    // What a node says to it is passed on, whatever that is.
    const box = await Box.listening(t);
    writeNodes(ask.folder, { box });
    box.script("/show", said(400, { error: "extract must be result" }), said(200, { exit_code: 0, stdout: '{"sid": "cli-1", "a": 1}' }));
    const all = '{"sid": "box/cli-1", "extract": "all", "limit": 3}';
    assert.deepEqual(await tell(ask, "show", all), { isError: true, text: '{"error": "extract must be result", "node": "box"}' });
    assert.deepEqual(await tell(ask, "show", all), { isError: false, text: '{"sid": "box/cli-1", "a": 1}' });
    assert.deepEqual(box.asked("/show"), Array(2).fill({ sid: "cli-1", limit: "3", extract: "all" }));
  });

  test("starts a task on another machine, and tells what comes of it there", async (t) => {
    const [ask, box] = [await served(t), await Box.listening(t)];
    writeNodes(ask.folder, { box });
    const told = async (name: string, args: object): Promise<readonly [boolean, Record<string, unknown>]> => {
      const { isError, text } = await tell(ask, name, JSON.stringify(args));
      return [isError, JSON.parse(text) as Record<string, unknown>];
    };
    const done = { exit_code: 0, stdout: "", stderr: "" };
    const sid = "box/cli-stub-1";
    assert.deepEqual(await told("start", { target: "box/cli:stub", text: "x", report: 1, run: "r" }), [false, { ...done, stdout: `{"sid": "${sid}"}`, sid, node: "box", run: "r" }]);
    assert.deepEqual(await told("start", { target: "box/cli:stub", run: 5 }), [true, { error: "run must be a string" }]);
    assert.deepEqual(await told("wait", { sid, timeout: 5 }), [false, { sid, activity: "done", timed_out: false, duration_sec: 1.5, process_exit_code: 0 }]);
    assert.deepEqual(await told("show", { sid }), [false, { sid, markdown: "fine", items: [{ text: "fine" }] }]);
    assert.deepEqual(await told("send", { sid, text: "more", steer: true }), [false, { ...done, sid }]);
    const [, { sessions, nodes }] = await told("sessions", {});
    assert.deepEqual([(sessions as { sid: string }[]).at(-1)?.sid, nodes], [sid, { box: "ok" }]);
    for (const name of ["stop", "resume", "restart", "archive"]) {
      box.script(`/${name}`, null, said(400, { error: "no" }));
      assert.deepEqual([await told(name, { sid }), await told(name, { sid })], [[false, done], [true, { error: "no", node: "box" }]]);
    }
  });

  test("gives a list that is nested beyond all sense as text, like Python", async (t) => {
    const nested = (depth: number): unknown => (depth === 0 ? "x" : [nested(depth - 1)]);
    // The list, its rows and a row are three levels, and the value in the innermost list is one more.
    for (const [depth, isText] of [[96, false], [97, true]] as const) {
      const ask = await served(t, { "acp-2": { ...ENTRY, attention: nested(depth) } });
      const { isError, text } = await tell(ask, "sessions");
      assert.deepEqual([isError, "stdout" in (JSON.parse(text) as object)], [false, isText], `${depth}`);
    }
  });

  test("asks the Core for what its arguments say", async () => {
    const { core, seen } = spy();
    const handler = routesOf(core);
    const send = (name: string, args: string): Promise<Reply> => handler(request("POST", "/mcp", { body: call(name, args) }));
    /** The words for the command of Vibe Island, as its step will make them. */
    const wordsFor = (question: IslandQuestion): (string | number)[] => {
      if (question.what === "earlier") return ["earlier", "--limit", String(Math.min(question.limit ?? 20, 50))];
      if (question.what === "inbox") return ["inbox", ...(question.limit === null ? [] : ["--limit", question.limit])];
      if (question.what === "tasks") return ["tasks", ...(question.pending ? ["--pending"] : [])];
      const seconds = question.what === "find" ? Math.min(question.timeout ?? 30, 600) : 0;
      return ["find", question.what === "find" ? question.q : "", "--timeout", String(seconds), Math.max(60, seconds + 5)];
    };
    for (const { tool, field, json, asked, error } of httpVectors.values) {
      seen.length = 0;
      const { isError, text } = toldIn(await send(tool, `{"q": "x", "${field}": ${json}}`));
      const what = `${tool} ${json}`;
      assert.deepEqual([isError, text], error === null ? [false, "{}"] : [true, writeJson({ error })], what);
      const [question] = seen.map(([, , [first]]) => first as IslandQuestion);
      assert.deepEqual(question === undefined ? null : wordsFor(question), asked, what);
    }
    seen.length = 0;
    for (const { json, error } of httpVectors.wait_tools) {
      const { text } = toldIn(await send("wait", json));
      assert.equal(text, error === null ? "{}" : writeJson({ error }), json);
    }
    const [last] = seen.at(-2)?.[2] ?? [];
    assert.deepEqual(last, { sid: "\ufffd", timeout: 45 }); // It was half an emoji.
  });

  test("tells the Core who asks", async () => {
    const { core, seen } = spy();
    const asked = request("POST", "/mcp", { body: call("sessions"), headers: { "X-Paihuo-Hop": "1" } });
    await routesOf(core)(asked);
    assert.deepEqual(seen, [["sessions", { hop: true, may: "all", gone: asked.gone }, []]]);
  });
});
