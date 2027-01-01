import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { writeFileSync } from "node:fs";
import { join } from "node:path";

import { Core } from "../src/core/core.ts";
import type { Caller } from "../src/core/core.ts";
import { writeJson } from "../src/os/json.ts";
import { installation } from "./core-help.ts";
import { httpVectors } from "./http-help.ts";
import { Box, said, writeNodes } from "./node-help.ts";
import { enable, writePlugin } from "./plugin-help.ts";
import { KEY, bodyOf, refusal, request, routesOf, served, spy } from "./route-help.ts";
import type { Asked } from "./route-help.ts";

test("without the key there is /health, and nothing else", async (t) => {
  const ask = await served(t);
  const { status, text } = await ask("GET", "/health", { key: null });
  const none = { plugins: 0, nodes: 0 };
  const targets = { island: null, acp: 1, cli: 3, a2a: 0, ...none };
  assert.equal(status, 200);
  assert.equal(text, writeJson({ status: "ok", version: httpVectors.version, targets, island: "missing", paused: false }));
  const gets = "targets wait show sessions pending usage earlier find tasks inbox mcp mcp/ none".split(" ");
  const posts = "start send stop archive open resume restart transcript mcp mcp/ none a2a/acp:mock/ a2a/none health".split(" ");
  const others = [["DELETE", "mcp"], ["DELETE", "x"], ["PUT", "x"], ["PATCH", "mcp"]];
  const asked = [...gets.map((name) => ["GET", name]), ...posts.map((name) => ["POST", name]), ...others];
  const unauthorized = { status: 401, headers: { "WWW-Authenticate": "Bearer" }, text: '{"error": "unauthorized"}' };
  for (const [method = "", name = ""] of asked) {
    for (const key of [null, "Bearer wrong", `Basic ${KEY}`]) {
      assert.deepEqual(await ask(method, `/${name}`, { key, body: "{" }), unauthorized, `${method} ${name}`);
    }
  }
});

describe("routes", () => {
  test("ask the Core, and give its answer", async (t) => {
    const ask = await served(t);
    for (const path of ["/sessions", "/sessions?x=1", "/sessions;x", "//sessions", "http://box/sessions#x"]) {
      const { status, text, headers } = await ask("GET", path);
      assert.deepEqual([status, headers], [200, {}]);
      assert.match(text ?? "", /^\{"exit_code": 0, "stdout": "\{\\"sessions\\": \[\{\\"sid\\": \\"acp-1\\"/, path);
    }
    assert.match(String(bodyOf(await ask("GET", "/targets"))["stdout"]), /"id": "cli:it's one"/);
    assert.match(String(bodyOf(await ask("GET", "/pending"))["stdout"]), /^\{"sessions": \[\]\}$/);
    assert.equal(bodyOf(await ask("GET", "/show?sid=acp-1&extract=result"))["result"], "fine");
    const shown = '{"sid": "acp-1", "markdown": "one\\ntwo\\nRESULT: fine\\n", "items": [{"text": "two"}]}';
    assert.equal(bodyOf(await ask("GET", "/show?sid=+acp-1%20&limit=1&offset=1"))["stdout"], shown);
    const row = { sid: "acp-1", activity: "done", timed_out: false, duration_sec: null, process_exit_code: null };
    assert.deepEqual(bodyOf(await ask("GET", "/wait?sid=+acp-1%20&timeout=1")), row);
    assert.deepEqual(await refusal(ask("GET", "/wait?sid=acp-1&run=one")), [400, "provide sid, sids, or run, not multiple"]);
    const archived = await ask("POST", "/archive", { body: '{"sid": " acp-1 ", "more": 1}' });
    assert.deepEqual(bodyOf(archived), { exit_code: 0, stdout: "", stderr: "" });
    assert.equal(bodyOf(await ask("GET", "/sessions"))["stdout"], '{"sessions": []}');
  });

  test("tell the Core who asks", async () => {
    const { core, seen } = spy();
    const handler = routesOf(core);
    const far = request("GET", "/sessions", { headers: { "X-Paihuo-Hop": "" } });
    await handler(far);
    await handler(request("GET", `/show?sid=a&limit=${"9".repeat(400)}`));
    await handler(request("GET", "/show?sid=b&limit=&offset=2&extract=+result"));
    await handler(request("POST", "/archive", { body: '{"sid": "\\ud83dx"}' }));
    const near = seen.map(([, { gone }]): Caller => ({ hop: false, may: "all", gone }));
    assert.deepEqual(seen, [
      ["sessions", { hop: true, may: "all", gone: far.gone }, []],
      ["show", near[1], [{ sid: "a", limit: Infinity, offset: 0, extract: "" }]],
      ["show", near[2], [{ sid: "b", limit: null, offset: 2, extract: "result" }]],
      ["archive", near[3], ["\ufffdx"]],
    ]);
  });

  test("a conversation is asked for with all fields, whatever they are", async (t) => {
    const seen: unknown[] = [];
    const answer = { status: 200, body: { id: "ho_x", reused: false } };
    const core = { transcript: async (_: Caller, fields: unknown) => (seen.push(fields), answer) } as unknown as Core;
    const asked = request("POST", "/transcript", { body: '{"sid": 5, "more": [1]}' });
    const { status, text } = await routesOf(core)(asked);
    assert.deepEqual([status, text], [200, '{"id": "ho_x", "reused": false}']);
    assert.deepEqual(seen, [new Map<string, unknown>([["sid", 5], ["more", [1]]])]);
    const ask = await served(t);
    assert.deepEqual(await refusal(ask("POST", "/transcript", { body: "[]" })), [400, "invalid json"]);
    assert.deepEqual(await refusal(ask("POST", "/transcript", { body: "" })), [400, "sid, or target and native_id, required"]);
    assert.deepEqual(await refusal(ask("GET", "/transcript")), [404, "not found"]); // It writes a file.
  });

  test("tell the Core all that was asked", async () => {
    const { core, seen } = spy();
    const handler = routesOf(core);
    for (const target of [
      "/usage?limit=1", "/tasks", "/tasks?pending=+YES", "/tasks?pending=0", "/earlier", "/earlier?limit=+7",
      "/find?q=+a%20&timeout=30", "/find?q=%E6%B4%BE", "/inbox", "/inbox?limit=+007+", `/inbox?limit=${"9".repeat(30)}`,
    ]) await handler(request("GET", target));
    for (const path of ["/resume", "/restart"]) await handler(request("POST", path, { body: '{"sid": " x "}' }));
    assert.deepEqual(seen.map(([name, , others]) => [name, ...others]), [
      ["island", { what: "usage" }],
      ["island", { what: "tasks", pending: false }],
      ["island", { what: "tasks", pending: true }],
      ["island", { what: "tasks", pending: false }],
      ["island", { what: "earlier", limit: null }],
      ["island", { what: "earlier", limit: 7 }],
      ["island", { what: "find", q: " a ", timeout: 30 }], // As it was typed, like paihuo.py.
      ["island", { what: "find", q: "\u6d3e", timeout: null }],
      ["island", { what: "inbox", limit: null }],
      ["island", { what: "inbox", limit: "007" }],
      ["island", { what: "inbox", limit: "9".repeat(30) }],
      ["resume", "resume", " x "],
      ["resume", "restart", " x "],
    ]);
  });

  test("only what is there", async (t) => {
    const ask = await served(t);
    const gets = "/ /none /start /sessions/ /Sessions /mcp/x * http://box /a2a /__proto__".split(" ");
    for (const path of gets) assert.deepEqual(await refusal(ask("GET", path)), [404, "not found"], path);
    for (const path of ["/none", "/health", "/sessions"]) {
      assert.deepEqual(await refusal(ask("POST", path)), [404, "not found"], path);
    }
    for (const what of ["PUT /start", "PATCH /none", "DELETE /sessions", "PUT /mcp"]) {
      const [method = "", path = ""] = what.split(" ");
      assert.deepEqual(await refusal(ask(method, path)), [405, "method not allowed"], what);
    }
    for (const method of ["PUT", "PATCH", "DELETE"]) {
      assert.deepEqual(await refusal(ask(method, "/health", { key: null })), [405, "method not allowed"]);
    }
    for (const method of ["HEAD", "OPTIONS", "TRACE"]) {
      assert.deepEqual(await refusal(ask(method, "/health", { key: null })), [501, `Unsupported method ('${method}')`]);
    }
  });

  test("leave it to another machine to check what is for its targets and sessions", async (t) => {
    const [ask, box] = [await served(t), await Box.listening(t)];
    writeNodes(ask.folder, { box });
    const start = (fields: object, more: Asked = {}) => ask("POST", "/start", { ...more, body: JSON.stringify(fields) });
    const odd = { text: "", report: [1.5], folder: 5, model: null };
    assert.equal(bodyOf(await start({ target: " box/cli:stub ", run: " r ", more: 1, ...odd }))["run"], "r");
    await start({ target: "box/cli:stub" });
    assert.deepEqual(box.asked("/start"), [{ ...odd, target: "cli:stub" }, { target: "cli:stub" }]);
    assert.match(box.heard[0]?.body ?? "", /"report": \[1\.5\]/);
    // The run is only for this one, and so is the question whether the node may be asked.
    for (const run of [5, "", " "]) assert.deepEqual(await refusal(start({ target: "box/cli:stub", run })), [400, "run must be a string"]);
    assert.deepEqual(await refusal(start({ target: "box/cli:stub", run: 5 }, { headers: { "X-Paihuo-Hop": "1" } })), [400, "no second hop"]);
    const send = (fields: object) => ask("POST", "/send", { body: JSON.stringify({ sid: "box/cli-stub-1", ...fields }) });
    await send({ text: "more", steer: [null], effort: "high", other: 1 });
    assert.deepEqual(box.asked("/send"), [{ text: "more", steer: [null], effort: "high", sid: "cli-stub-1" }]);
    assert.deepEqual([await refusal(send({ text: "" })), await refusal(send({ text: "x", model: 5 }))], [[400, "text required"], [400, "model must be a string"]]);
    box.script("/show", said(400, { error: "extract must be result" }));
    assert.deepEqual(bodyOf(await ask("GET", "/show?sid=box/x&limit=2&extract=all")), { error: "extract must be result", node: "box" });
    assert.deepEqual([await refusal(ask("GET", "/show?sid=box/x&limit=x")), box.asked("/show")], [[400, "limit must be an integer"], [{ sid: "x", limit: "2", extract: "all" }]]);
    assert.equal((bodyOf(await ask("GET", "/health", { key: null }))["targets"] as Record<string, unknown>)["nodes"], 1);
  });
});

test("/targets, its tool and /health tell of plugins", async (t) => {
  const ask = await served(t);
  const count = async (): Promise<unknown> => (bodyOf(await ask("GET", "/health", { key: null }))["targets"] as Record<string, unknown>)["plugins"];
  assert.deepEqual([bodyOf(await ask("GET", "/targets"))["plugins"], await count()], [undefined, 0]);
  writePlugin(ask.folder, "echo");
  enable(ask.folder, "echo", "2026");
  const states = { echo: "ok", 2026: `name in plugins.json must be 1 to 32 of a-z, 0-9 and -, with a letter first` };
  const { text } = await ask("GET", "/targets");
  const { stdout, ...others } = JSON.parse(text ?? "") as { stdout: string };
  assert.deepEqual(others, { exit_code: 0, stderr: "", island: "missing", plugins: states });
  assert.match(text ?? "", /"plugins": \{"echo": "ok", "2026"/); // In the order of the file.
  const ids = (JSON.parse(stdout) as { targets: { id: string }[] }).targets.map(({ id }) => id);
  assert.deepEqual([ids.slice(-2), await count()], [["echo:one", "echo:two"], 2]);
  const call = { jsonrpc: "2.0", id: 1, method: "tools/call", params: { name: "targets", arguments: {} } };
  const { result } = bodyOf(await ask("POST", "/mcp", { headers: { "Content-Type": "application/json" }, body: JSON.stringify(call) })) as { result: { content: { text: string }[] } };
  const told = JSON.parse(result.content[0]?.text ?? "") as { targets: { id: string }[]; plugins: object };
  assert.deepEqual([told.plugins, told.targets.map(({ id }) => id)], [states, ids]);
  // Nobody can ask for them over A2A.
  assert.equal((await ask("GET", "/a2a/echo:one/.well-known/agent-card.json", { key: null })).status, 404);
});

test("the numbers in a query", async (t) => {
  const ask = await served(t);
  for (const { raw, earlier, inbox, find } of httpVectors.numbers) {
    const value = encodeURIComponent(raw);
    const paths = [`/earlier?limit=${value}`, `/inbox?limit=${value}`, `/find?q=x&timeout=${value}`];
    for (const [index, error] of [earlier, inbox, find].entries()) {
      const path = paths[index] ?? "";
      const answer = await ask("GET", path);
      if (error === null) assert.deepEqual([answer.status, bodyOf(answer)["exit_code"]], [200, 127], path);
      else assert.deepEqual([answer.status, answer.text], [400, writeJson({ error })], path);
    }
  }
  for (const query of ["", "?q=", "?q=+%20", "?timeout=x"]) {
    assert.deepEqual(await refusal(ask("GET", `/find${query}`)), [400, "q required"]);
  }
  for (const [query, error] of [
    ["", "sid required"],
    ["?sid=%20&limit=x", "sid required"],
    ["?sid=x/y&limit=x&offset=x", "limit must be an integer"],
    ["?sid=x&limit=-1", "limit must be an integer"],
    ["?sid=x&offset=1.0", "offset must be an integer"],
    ["?sid=x&limit=+1+&offset=%C2%B2", "offset must be an integer"],
    ["?sid=acp-1&extract=all", "extract must be result"],
  ] as const) {
    assert.deepEqual(await refusal(ask("GET", `/show${query}`)), [400, error], query);
  }
});

describe("a body", () => {
  test("has to be one JSON object, before anything else is looked at", async (t) => {
    const ask = await served(t);
    const odd = ["{", "[]", "5", '"x"', "null", "\ufeff{}", '{"sid": "acp-1"} x'];
    const large = ["[".repeat(490_000), `{"n": ${"9".repeat(4001)}}`, null];
    for (const path of ["/start", "/send", "/stop", "/archive", "/resume", "/none"]) {
      for (const body of [...odd, ...large, Buffer.from([0xff])]) {
        const what = `${path} ${String(body).slice(0, 20)}`;
        assert.deepEqual(await refusal(ask("POST", path, { body })), [400, "invalid json"], what);
      }
    }
    const sids = ["null", '" "', "5", '["acp-1"]', "NaN", '"acp-1", "sid": ""'].map((sid) => `{"sid": ${sid}}`);
    for (const body of ["", "{}", " {} ", ...sids]) {
      for (const path of ["/send", "/stop", "/archive", "/open", "/resume", "/restart"]) {
        assert.deepEqual(await refusal(ask("POST", path, { body })), [400, "sid required"], body);
      }
    }
    assert.deepEqual(await refusal(ask("POST", "/archive", { body: '{"sid": "acp-2"}' })), [404, "sid not found"]);
    assert.deepEqual(await refusal(ask("POST", "/open", { body: '{"sid": "acp-1"}' })), [400, "only cli sessions can open"]);
    const kind = await refusal(ask("POST", "/resume", { body: '{"sid": "acp-1"}' }));
    assert.deepEqual(kind, [400, "acp session cannot resume or restart"]);
  });
});

test("/events keeps pause that occurs during the initial snapshot", async (t) => {
  const { folder, clock, say } = installation(t, null);
  writeFileSync(join(folder, "acp-targets.json"), JSON.stringify(httpVectors.a2a.acp));
  writeFileSync(join(folder, "cli-targets.json"), JSON.stringify(httpVectors.a2a.cli));
  const core = await Core.prepare({ folder, home: "/nonexistent", keepDays: 0, clock, say, environment: process.env });
  await core.begin();
  t.after(async () => {
    await core.stopAgents();
    await core.end();
  });
  const me: Caller = { hop: false, may: "all", gone: new AbortController().signal };
  const snapshot = core.eventsSnapshot.bind(core);
  let hooked = false;
  core.eventsSnapshot = (reason?: string) => {
    const snap = snapshot(reason);
    if (reason === "snapshot" && !hooked) {
      hooked = true;
      core.setPaused(me, true);
    }
    return snap;
  };
  const handler = routesOf(core);
  const gone = new AbortController();
  const frames: Record<string, unknown>[] = [];
  const reply = await handler(
    request("GET", "/events", { key: `Bearer ${KEY}`, headers: { Origin: "http://127.0.0.1:8977" }, gone: gone.signal }),
  );
  await reply.stream!((chunk) => {
    for (const block of chunk.split("\n\n")) {
      if (!block.includes("data:")) continue;
      const dataLine = block.split("\n").find((line) => line.startsWith("data:"));
      if (dataLine !== undefined) frames.push(JSON.parse(dataLine.slice(5).trim()) as Record<string, unknown>);
    }
    if (frames.some((frame) => frame["reason"] === "pause" && frame["paused"] === true)) gone.abort();
    return true;
  }, gone.signal);
  assert.ok(frames.some((frame) => frame["reason"] === "snapshot"));
  assert.ok(frames.some((frame) => frame["reason"] === "pause" && frame["paused"] === true));
});
