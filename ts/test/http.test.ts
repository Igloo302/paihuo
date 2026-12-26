import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import type { Caller } from "../src/core/core.ts";
import { Key } from "../src/ingress/admit.ts";
import { routes } from "../src/ingress/http.ts";
import type { Reply, Request } from "../src/ingress/reply.ts";
import { writeJson } from "../src/os/json.ts";
import { installation } from "./core-help.ts";
import { httpVectors } from "./http-help.ts";

const KEY = "the-key-of-this-test";
const OVER = { activity: "done", result: "fine", expired: true, settled: true };
const ENTRY = { target: "acp:mock", kind: "acp", at: "2026-12-24T01:02:03Z", ...OVER };

interface Asked {
  readonly headers?: Readonly<Record<string, string>>;
  readonly body?: string | Buffer | null;
  /** The Authorization header; by default the right one, null for none. */
  readonly key?: string | null;
}

function request(method: string, target: string, { headers = {}, body = "", key = `Bearer ${KEY}` }: Asked = {}): Request {
  const all = new Map(Object.entries(headers).map(([name, value]) => [name.toLowerCase(), value]));
  if (key !== null) all.set("authorization", key);
  return {
    method,
    target,
    gone: new AbortController().signal,
    header: (name) => all.get(name.toLowerCase()) ?? null,
    body: async () => (typeof body === "string" ? Buffer.from(body) : body),
  };
}

type Ask = (method: string, target: string, asked?: Asked) => Promise<Reply>;

/** Asks a real Core with one session. */
async function served(t: TestContext): Promise<Ask> {
  const logs = { "acp-1.md": "one\ntwo\nRESULT: fine\n" };
  const { folder, clock, say } = installation(t, { sessions: { "acp-1": ENTRY } }, logs);
  writeFileSync(join(folder, "acp-targets.json"), JSON.stringify(httpVectors.a2a.acp));
  writeFileSync(join(folder, "cli-targets.json"), JSON.stringify(httpVectors.a2a.cli));
  const core = await Core.prepare({ folder, home: "/nonexistent", keepDays: 0, clock, say });
  await core.begin();
  t.after(() => core.end());
  const handler = routes(core, new Key(KEY));
  return async (method, target, asked) => {
    const found = await handler(request(method, target, asked));
    assert.ok(!`${found.text}${JSON.stringify(found.headers)}`.includes(KEY));
    return found;
  };
}

function bodyOf({ text }: Reply): Record<string, unknown> {
  return JSON.parse(text ?? "null") as Record<string, unknown>;
}

/** The status and the reason. */
async function refusal(answer: Promise<Reply>): Promise<readonly [number, unknown]> {
  const found = await answer;
  return [found.status, bodyOf(found)["error"]];
}

test("without the key there is /health, and nothing else", async (t) => {
  const ask = await served(t);
  const { status, text } = await ask("GET", "/health", { key: null });
  const none = { grokbot: 0, gemini: 0, doubao: 0, plugins: 0, nodes: 0 };
  const targets = { island: null, acp: 1, cli: 3, a2a: 0, ...none };
  assert.equal(status, 200);
  assert.equal(text, writeJson({ status: "ok", version: httpVectors.version, targets, island: "missing" }));
  const gets = "targets wait show sessions pending usage earlier find tasks inbox mcp mcp/ none".split(" ");
  const posts = "start send stop archive resume restart transcript mcp mcp/ none a2a/acp:mock/ a2a/none health".split(" ");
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
    const archived = await ask("POST", "/archive", { body: '{"sid": " acp-1 ", "more": 1}' });
    assert.deepEqual(bodyOf(archived), { exit_code: 0, stdout: "", stderr: "" });
    assert.equal(bodyOf(await ask("GET", "/sessions"))["stdout"], '{"sessions": []}');
  });

  test("tell the Core who asks", async () => {
    const seen: [string, Caller, unknown[]][] = [];
    const core = new Proxy({}, {
      get: (_, name) => async (caller: Caller, ...others: unknown[]) => {
        seen.push([String(name), caller, others]);
        return { status: 200, body: {} };
      },
    }) as Core;
    const handler = routes(core, new Key(KEY));
    const far = request("GET", "/sessions", { headers: { "X-Paihuo-Hop": "" } });
    await handler(far);
    await handler(request("GET", `/show?sid=a&limit=${"9".repeat(400)}`));
    await handler(request("GET", "/show?sid=b&limit=&offset=2&extract=+result"));
    await handler(request("POST", "/archive", { body: '{"sid": "\\ud83dx"}' }));
    const near = seen.map(([, { gone }]) => ({ hop: false, may: "all", gone }));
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
    const { status, text } = await routes(core, new Key(KEY))(asked);
    assert.deepEqual([status, text], [200, '{"id": "ho_x", "reused": false}']);
    assert.deepEqual(seen, [new Map<string, unknown>([["sid", 5], ["more", [1]]])]);
    const ask = await served(t);
    assert.deepEqual(await refusal(ask("POST", "/transcript", { body: "[]" })), [400, "invalid json"]);
    assert.deepEqual(await refusal(ask("POST", "/transcript", { body: "" })), [400, "sid, or target and native_id, required"]);
    assert.deepEqual(await refusal(ask("GET", "/transcript")), [404, "not found"]); // It writes a file.
  });

  test("tell the Core all that was asked", async () => {
    const seen: unknown[][] = [];
    const core = new Proxy({}, {
      get: (_, name) => async (_caller: Caller, ...others: unknown[]) => {
        seen.push([name, ...others]);
        return { status: 200, body: {} };
      },
    }) as Core;
    const handler = routes(core, new Key(KEY));
    for (const target of [
      "/usage?limit=1", "/tasks", "/tasks?pending=+YES", "/tasks?pending=0", "/earlier", "/earlier?limit=+7",
      "/find?q=+a%20&timeout=30", "/find?q=%E6%B4%BE", "/inbox", "/inbox?limit=+007+", `/inbox?limit=${"9".repeat(30)}`,
    ]) await handler(request("GET", target));
    for (const path of ["/resume", "/restart"]) await handler(request("POST", path, { body: '{"sid": " x "}' }));
    assert.deepEqual(seen, [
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

  test("say what comes later", async (t) => {
    const ask = await served(t);
    const words = (what: string) => [501, `${what} is not in the TypeScript version of paihuo yet`];
    assert.deepEqual(await refusal(ask("GET", "/wait?sid=acp-1")), words("/wait"));
    for (const path of ["/start", "/send", "/stop"]) {
      assert.deepEqual(await refusal(ask("POST", path, { body: "{}" })), words(path));
    }
    assert.deepEqual(await refusal(ask("GET", "/a2a/acp:mock/", { key: null })), words("/a2a"));
    assert.deepEqual(await refusal(ask("POST", "/a2a/acp:mock/", { body: "{}" })), words("/a2a"));
    const ping = '{"jsonrpc": "2.0", "id": 1, "method": "ping"}';
    assert.deepEqual(await refusal(ask("POST", "/mcp", { body: ping })), words("/mcp"));
  });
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
      for (const path of ["/archive", "/resume", "/restart"]) {
        assert.deepEqual(await refusal(ask("POST", path, { body })), [400, "sid required"], body);
      }
    }
    assert.deepEqual(await refusal(ask("POST", "/archive", { body: '{"sid": "acp-2"}' })), [404, "sid not found"]);
    const kind = await refusal(ask("POST", "/resume", { body: '{"sid": "acp-1"}' }));
    assert.deepEqual(kind, [400, "acp session cannot resume or restart"]);
  });
});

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

  test("looks at a message before it says that it comes later", async (t) => {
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
    for (const [body, version] of [['{"method": "initialize"}', "1999-01-01"], ["{}", oldest], ["[{}]", newest]] as const) {
      const headers = { "MCP-Protocol-Version": version };
      assert.equal((await ask("POST", "/mcp/", { body, headers })).status, 501, body);
    }
  });
});

test("/a2a knows which targets there are, and says no more yet", async (t) => {
  const ask = await served(t);
  const unknown = [404, "unknown A2A target: use /a2a/acp:<name>/ or /a2a/cli:<name>/"];
  for (const { path, card, call } of httpVectors.a2a.paths) {
    const target = path.replaceAll(" ", "%20");
    const got = await refusal(ask("GET", target, { key: null }));
    if (card) assert.equal(got[0], 501, path);
    else if (/^\/(a2a|\.well-known)\//.test(path)) assert.deepEqual(got, unknown, path);
    else assert.equal(got[0], 401, path);
    if (!path.startsWith("/a2a/")) continue;
    const answer = await refusal(ask("POST", target, { body: null }));
    if (call) assert.equal(answer[0], 413, path);
    else assert.deepEqual(answer, unknown, path);
  }
  assert.equal((await ask("POST", "/a2a/acp:mock", { body: null })).text, httpVectors.too_large_for_a2a);
});
