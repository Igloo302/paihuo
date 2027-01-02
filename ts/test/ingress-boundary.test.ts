/** Tests for Transport/Ingress isolation, Authenticator, CallerIdentity, and #117 ingress fixes. */

import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { createServer } from "node:http";
import type { AddressInfo } from "node:net";
import { connect } from "node:net";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import type { Caller } from "../src/core/core.ts";
import { Key } from "../src/ingress/admit.ts";
import { Exchange } from "../src/ingress/exchange.ts";
import { routes } from "../src/ingress/http.ts";
import { HOST, LIMITS, loopbackTransport } from "../src/ingress/listen.ts";
import { BODY_MAX } from "../src/ingress/reply.ts";
import type { Handler, Reply, Request } from "../src/ingress/reply.ts";
import { CALLER_NAME_MAX, keyAuthenticator, sanitizeCallerName } from "../src/ingress/transport.ts";
import type { AuthDecision, Authenticator, Ingress, Transport } from "../src/ingress/transport.ts";
import { installation } from "./core-help.ts";
import { KEY, bodyOf, request, spy, textOf } from "./route-help.ts";

interface MemoryIngress extends Ingress {
  send(req: Request): Promise<Reply>;
  readonly closed: boolean;
}

/** Pure in-memory Transport with zero node:http and zero TCP sockets. */
function memoryTransport(): Transport<MemoryIngress> {
  return {
    async start(handler: Handler): Promise<MemoryIngress> {
      let closed = false;
      return {
        get closed() {
          return closed;
        },
        async send(req: Request): Promise<Reply> {
          assert.equal(closed, false, "transport is closed");
          return handler(req);
        },
        close() {
          closed = true;
        },
        async end() {
          closed = true;
        },
      };
    },
  };
}

async function prepareCore(t: TestContext): Promise<Core> {
  const { folder, clock, say } = installation(t, null);
  writeFileSync(join(folder, "cli-targets.json"), JSON.stringify([{ name: "clip", cmd: "echo", extract: "last-line" }]));
  writeFileSync(join(folder, "acp-targets.json"), JSON.stringify([{ name: "acpx", cmd: "echo", permission: "readonly" }]));
  const core = await Core.prepare({ folder, home: "/nonexistent", keepDays: 0, clock, say, environment: process.env });
  await core.begin();
  t.after(async () => {
    await core.stopAgents();
    await core.end();
  });
  return core;
}

/** Sends a raw HTTP/1.1 request on loopback, optionally half-closing immediately (early EOF). */
function rawExchange(port: number, payload: string, halfClose: boolean): Promise<string> {
  return new Promise((resolve, reject) => {
    const socket = connect({ port, host: HOST, allowHalfOpen: true });
    let response = "";
    socket.setEncoding("utf8");
    socket.on("data", (chunk: string) => (response += chunk));
    socket.on("end", () => {
      socket.destroy();
      resolve(response);
    });
    socket.on("error", reject);
    socket.on("connect", () => {
      if (halfClose) socket.end(payload);
      else socket.write(payload);
    });
  });
}

describe("synthetic in-memory transport", () => {
  test("drives HTTP, SSE /events?once=1, MCP, and A2A routes identically without sockets", async (t) => {
    const core = await prepareCore(t);
    const handler = routes(core, keyAuthenticator(new Key(KEY)), (line) => assert.fail(line));
    const ingress = await memoryTransport().start(handler);
    t.after(() => ingress.end());

    // Public /health
    const health = await ingress.send(request("GET", "/health", { key: null }));
    assert.equal(health.status, 200);
    assert.equal(bodyOf(health)["status"], "ok");

    // Auth enforcement on protected routes
    const unauth = await ingress.send(request("GET", "/targets", { key: null }));
    assert.equal(unauth.status, 401);
    assert.deepEqual(unauth.headers, { "WWW-Authenticate": "Bearer" });
    assert.equal(bodyOf(unauth)["error"], "unauthorized");

    // Authenticated /targets and /sessions
    const targets = await ingress.send(request("GET", "/targets"));
    assert.equal(targets.status, 200);
    assert.match(String(bodyOf(targets)["stdout"]), /"id": "cli:clip"/);

    const sessions = await ingress.send(request("GET", "/sessions"));
    assert.equal(sessions.status, 200);
    assert.equal(bodyOf(sessions)["stdout"], '{"sessions": []}');

    // SSE GET /events?once=1 over memoryTransport
    const evReply = await ingress.send(request("GET", "/events?once=1"));
    assert.equal(evReply.status, 200);
    assert.equal(evReply.headers["Content-Type"], "text/event-stream; charset=utf-8");
    assert.equal(typeof evReply.stream, "function");
    const chunks: string[] = [];
    await evReply.stream!((chunk) => (chunks.push(chunk), true), new AbortController().signal);
    const sseText = chunks.join("");
    assert.match(sseText, /^event: status\ndata: /);
    const dataLine = sseText.split("\n").find((line) => line.startsWith("data:")) ?? "";
    const snapshot = JSON.parse(dataLine.slice(5).trim()) as { reason: string; paused: boolean };
    assert.deepEqual([snapshot.reason, snapshot.paused], ["snapshot", false]);

    // /start validation
    const missingTarget = await ingress.send(request("POST", "/start", { body: '{"text": "hi"}' }));
    assert.equal(missingTarget.status, 400);
    assert.equal(bodyOf(missingTarget)["error"], "target required");

    const badJson = await ingress.send(request("POST", "/start", { body: "{" }));
    assert.equal(badJson.status, 400);
    assert.equal(bodyOf(badJson)["error"], "invalid json");

    // MCP initialize
    const mcpInit = await ingress.send(
      request("POST", "/mcp", { body: '{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}' }),
    );
    assert.equal(mcpInit.status, 200);
    assert.equal((bodyOf(mcpInit)["result"] as { serverInfo: { name: string } }).serverInfo.name, "paihuo");

    // A2A public card + authenticated ListTasks
    const card = await ingress.send(request("GET", "/a2a/cli:clip/.well-known/agent-card.json", { key: null }));
    assert.equal(card.status, 200);
    assert.equal(bodyOf(card)["name"], "paihuo cli:clip");

    const a2aUnauth = await ingress.send(request("POST", "/a2a/cli:clip/", { key: null, body: "{}" }));
    assert.equal(a2aUnauth.status, 401);

    const a2aList = await ingress.send(
      request("POST", "/a2a/cli:clip/", { body: '{"jsonrpc": "2.0", "id": 7, "method": "ListTasks"}' }),
    );
    assert.equal(a2aList.status, 200);
    const a2aBody = JSON.parse(await textOf(a2aList)) as { id: number; result: { tasks: unknown[] } };
    assert.deepEqual([a2aBody.id, a2aBody.result.tasks], [7, []]);
  });
});

describe("pluggable Authenticator and scoped Caller.may", () => {
  test("inbox-scoped caller receives early 403 on valid, invalid, paused, MCP, and A2A routes", async (t) => {
    const core = await prepareCore(t);
    const inboxAuth: Authenticator = {
      authenticate(req) {
        if (req.header("Authorization") !== "Bearer inbox-token") {
          return { allowed: false, status: 401, error: "unauthorized", headers: { "WWW-Authenticate": "Bearer" } };
        }
        return { allowed: true, caller: { hop: false, may: { inbox: "demo" }, gone: req.gone } };
      },
    };
    const ingress = await memoryTransport().start(routes(core, inboxAuth, (line) => assert.fail(line)));
    t.after(() => ingress.end());

    const auth = { key: "Bearer inbox-token" };
    // Public /health still works
    assert.equal((await ingress.send(request("GET", "/health", { key: null }))).status, 200);
    // Wrong key gets 401
    assert.equal((await ingress.send(request("GET", "/targets", { key: "Bearer wrong" }))).status, 401);

    // Pause the core to verify scoped callers get 403 (never 503 dispatch_paused)
    core.setPaused({ hop: false, may: "all", gone: new AbortController().signal }, true);

    const httpCases = [
      ["GET", "/targets", ""],
      ["GET", "/sessions", ""],
      ["GET", "/pending", ""],
      ["GET", "/show?sid=cli-1", ""],
      ["GET", "/show?limit=notanint", ""],
      ["GET", "/wait?sid=cli-1&run=both", ""],
      ["GET", "/find", ""],
      ["GET", "/events", ""],
      ["POST", "/start", '{"target": "cli:clip", "text": "hi"}'],
      ["POST", "/start", "{"],
      ["POST", "/send", "{"],
      ["POST", "/stop", "{}"],
      ["POST", "/archive", "{}"],
      ["POST", "/open", "{}"],
      ["POST", "/resume", "{}"],
      ["POST", "/restart", "{}"],
      ["POST", "/pause", '{"paused": "not-bool"}'],
      ["POST", "/unpause", "{"],
      ["POST", "/transcript", "{"],
      ["POST", "/a2a/cli:clip/", "{"],
      ["POST", "/a2a/cli:nonexistent/", "{"],
    ] as const;

    for (const [method, path, body] of httpCases) {
      let bodyRead = false;
      const base = request(method, path, { ...auth, body });
      const tracked: Request = {
        ...base,
        async body() {
          bodyRead = true;
          return base.body();
        },
      };
      const res = await ingress.send(tracked);
      assert.equal(res.status, 403, `${method} ${path}`);
      assert.equal(bodyOf(res)["error"], "not allowed", `${method} ${path}`);
      assert.equal(bodyRead, false, `${method} ${path} should fail before body()`);
    }

    // Uniform JSON-RPC 403 envelope on GET/POST/DELETE /mcp and /mcp/
    for (const [method, path] of [
      ["GET", "/mcp"],
      ["GET", "/mcp/"],
      ["DELETE", "/mcp"],
      ["POST", "/mcp"],
    ] as const) {
      const res = await ingress.send(
        request(method, path, { ...auth, body: '{"jsonrpc": "2.0", "id": 1, "method": "ping"}' }),
      );
      assert.equal(res.status, 403, `${method} ${path}`);
      assert.deepEqual(bodyOf(res), { jsonrpc: "2.0", id: null, error: { code: -32600, message: "not allowed" } });
    }
  });

  test("denied() validates AuthDecision.status, preserves WWW-Authenticate on 401, and formats 403 on /mcp as JSON-RPC", async (t) => {
    const core = await prepareCore(t);
    const run = async (decision: AuthDecision, method: string, path: string): Promise<Reply> => {
      const auth: Authenticator = { authenticate: () => decision };
      return routes(core, auth, (line) => assert.fail(line))(request(method, path, { key: null }));
    };

    // Invalid status codes fall back to 401 with WWW-Authenticate: Bearer
    for (const badStatus of [200, 399, 600, 999, NaN, Infinity, 401.5]) {
      const res = await run({ allowed: false, status: badStatus }, "GET", "/targets");
      assert.equal(res.status, 401, String(badStatus));
      assert.equal(res.headers["WWW-Authenticate"], "Bearer");
      assert.equal(bodyOf(res)["error"], "unauthorized");
    }

    // 401 with custom headers merges WWW-Authenticate: Bearer unless already provided (case-insensitive)
    const merged = await run(
      { allowed: false, status: 401, error: "expired", headers: { "X-Auth-Reason": "expired" } },
      "GET",
      "/targets",
    );
    assert.equal(merged.status, 401);
    assert.deepEqual(merged.headers, { "WWW-Authenticate": "Bearer", "X-Auth-Reason": "expired" });

    const customWww = await run(
      { allowed: false, status: 401, headers: { "www-authenticate": 'Bearer realm="custom"' } },
      "GET",
      "/targets",
    );
    assert.equal(customWww.status, 401);
    assert.deepEqual(customWww.headers, { "www-authenticate": 'Bearer realm="custom"' });

    // 401 on /mcp stays plain JSON (matching http.test.ts), while 403 on /mcp uses JSON-RPC envelope
    const mcp401 = await run({ allowed: false, status: 401 }, "POST", "/mcp");
    assert.equal(mcp401.status, 401);
    assert.deepEqual(bodyOf(mcp401), { error: "unauthorized" });
    assert.equal(mcp401.headers["WWW-Authenticate"], "Bearer");

    const mcp403 = await run(
      { allowed: false, status: 403, error: "scope denied", headers: { "X-Scope": "inbox" } },
      "POST",
      "/mcp",
    );
    assert.equal(mcp403.status, 403);
    assert.deepEqual(mcp403.headers, { "X-Scope": "inbox" });
    assert.deepEqual(bodyOf(mcp403), { jsonrpc: "2.0", id: null, error: { code: -32600, message: "scope denied" } });
  });
});

describe("default-off CallerIdentity and opt-in trusted proxy", () => {
  test("ignores spoofed proxy headers by default and never leaks headers or tokens into Caller", async () => {
    const { core, seen } = spy();
    const handler = routes(core, keyAuthenticator(new Key(KEY)), (line) => assert.fail(line));
    const spoofed = {
      "X-Forwarded-For": "10.0.0.1",
      "X-Forwarded-User": "spoofed-user",
      "Tailscale-User-Login": "spoofed@example.com",
      "X-Remote-User": "root",
    };

    await handler(request("GET", "/sessions", { headers: spoofed }));
    await handler(
      request("POST", "/mcp", {
        headers: spoofed,
        body: '{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "sessions", "arguments": {}}}',
      }),
    );

    assert.equal(seen.length, 2);
    for (const [, caller] of seen) {
      assert.equal(caller.name, undefined);
      assert.equal("name" in caller, false);
      assert.deepEqual(Object.keys(caller).sort(), ["gone", "hop", "may"]);
      assert.ok(!JSON.stringify(caller).includes(KEY));
    }
  });

  test("sanitizes Bidi, ZWSP, BOM, control, and lone-surrogate chars while preserving valid emoji", () => {
    assert.equal(sanitizeCallerName("  alice\u202ebob\u2066\u2069  "), "alicebob");
    assert.equal(sanitizeCallerName("\ufeff\u200balice\u200e@example.com\u200f"), "alice@example.com");
    assert.equal(sanitizeCallerName("a\ud800b\udfffc"), "abc");
    assert.equal(sanitizeCallerName("\u202e\u200b\ufeff\ud800\r\n\t "), undefined);
    assert.equal(sanitizeCallerName("a".repeat(CALLER_NAME_MAX + 50))?.length, CALLER_NAME_MAX);
    assert.equal(sanitizeCallerName("🎉".repeat(CALLER_NAME_MAX + 10)), "🎉".repeat(CALLER_NAME_MAX));
    assert.equal(sanitizeCallerName("alice 🎉"), "alice 🎉");
  });

  test("rejects credential headers and comma-folded values in trustedProxy.header", () => {
    for (const header of ["Authorization", "authorization", " Authorization ", "Cookie", "COOKIE", "Proxy-Authorization"]) {
      const auth = keyAuthenticator(new Key(KEY), { trustedProxy: { header } });
      const decision = auth.authenticate(
        request("GET", "/targets", {
          headers: { Cookie: "session=secret", "Proxy-Authorization": "Basic abc" },
        }),
        "/targets",
      );
      assert.equal(decision.allowed, true, header);
      if (decision.allowed) assert.equal(decision.caller.name, undefined, header);
    }

    // Comma-folded header rejected by { header }, while callback can parse explicitly
    const headerAuth = keyAuthenticator(new Key(KEY), { trustedProxy: { header: "Tailscale-User-Login" } });
    const folded = headerAuth.authenticate(
      request("GET", "/targets", { headers: { "Tailscale-User-Login": "alice@example.com, bob@example.com" } }),
      "/targets",
    );
    assert.equal(folded.allowed, true);
    if (folded.allowed) assert.equal(folded.caller.name, undefined);

    const cbAuth = keyAuthenticator(new Key(KEY), {
      trustedProxy: (req) => req.header("Tailscale-User-Login")?.split(",")[0],
    });
    const parsed = cbAuth.authenticate(
      request("GET", "/targets", { headers: { "Tailscale-User-Login": "alice@example.com, bob@example.com" } }),
      "/targets",
    );
    assert.equal(parsed.allowed, true);
    if (parsed.allowed) assert.equal(parsed.caller.name, "alice@example.com");
  });

  test("rejects duplicate proxy headers; duplicate Origin uses the first value like Python", async (t) => {
    const { core, seen } = spy();
    const auth = keyAuthenticator(new Key(KEY), { trustedProxy: { header: "Tailscale-User-Login" } });
    const ingress = await loopbackTransport(0, () => undefined).start(routes(core, auth, () => undefined));
    t.after(() => ingress.end());

    // Single trusted proxy header populates Caller.name
    const single = [
      "GET /sessions HTTP/1.1",
      "Host: 127.0.0.1",
      `Authorization: Bearer ${KEY}`,
      "Tailscale-User-Login: alice@example.com",
      "",
      "",
    ].join("\r\n");
    assert.match(await rawExchange(ingress.port, single, false), /^HTTP\/1\.1 200 /);
    assert.equal(seen.at(-1)?.[1].name, "alice@example.com");

    // Duplicate trusted proxy headers fail closed (Caller.name === undefined)
    const dupProxy = [
      "GET /sessions HTTP/1.1",
      "Host: 127.0.0.1",
      `Authorization: Bearer ${KEY}`,
      "Tailscale-User-Login: alice@example.com",
      "Tailscale-User-Login: evil@example.com",
      "",
      "",
    ].join("\r\n");
    assert.match(await rawExchange(ingress.port, dupProxy, false), /^HTTP\/1\.1 200 /);
    assert.equal(seen.at(-1)?.[1].name, undefined);

    // Duplicate Origin: first value wins (http.server headers.get), same as paihuo.py _mcp_admits / _events_response.
    const core2 = await prepareCore(t);
    const ingress2 = await loopbackTransport(0, () => undefined).start(
      routes(core2, keyAuthenticator(new Key(KEY)), () => undefined),
    );
    t.after(() => ingress2.end());

    const evilFirst = [
      "GET /mcp HTTP/1.1",
      "Host: 127.0.0.1",
      `Authorization: Bearer ${KEY}`,
      "Origin: http://evil.example",
      "Origin: http://127.0.0.1:8977",
      "",
      "",
    ].join("\r\n");
    assert.match(await rawExchange(ingress2.port, evilFirst, false), /^HTTP\/1\.1 403 /);

    const localFirst = (method: string, path: string, body: string) =>
      [
        `${method} ${path} HTTP/1.1`,
        "Host: 127.0.0.1",
        `Authorization: Bearer ${KEY}`,
        "Origin: http://localhost",
        "Origin: http://evil.example",
        ...(body === "" ? [] : [`Content-Length: ${Buffer.byteLength(body)}`]),
        "",
        body,
      ].join("\r\n");

    assert.match(await rawExchange(ingress2.port, localFirst("GET", "/mcp", ""), false), /^HTTP\/1\.1 405 /);
    assert.match(await rawExchange(ingress2.port, localFirst("DELETE", "/mcp", ""), false), /^HTTP\/1\.1 204 /);
    assert.match(await rawExchange(ingress2.port, localFirst("GET", "/events?once=1", ""), false), /^HTTP\/1\.1 200 /);
  });

  test("propagates trustedProxy Caller.name into A2A calls", async () => {
    const seenCallers: Caller[] = [];
    const fakeCore = {
      agent: async () => ({ remembers: false }),
      clientTasks: async (caller: Caller) => {
        seenCallers.push(caller);
        return { list: async () => ({ tasks: [], last: null, count: 0 }) };
      },
    } as unknown as Core;
    const auth = keyAuthenticator(new Key(KEY), { trustedProxy: { header: "Tailscale-User-Login" } });
    const handler = routes(fakeCore, auth, (line) => assert.fail(line));
    const res = await handler(
      request("POST", "/a2a/cli:clip/", {
        headers: { "Tailscale-User-Login": "dana@example.com" },
        body: '{"jsonrpc": "2.0", "id": 1, "method": "ListTasks"}',
      }),
    );
    assert.equal(res.status, 200);
    await textOf(res);
    assert.equal(seenCallers.length, 1);
    assert.equal(seenCallers[0]?.name, "dana@example.com");
  });
});

describe("#117 ingress and routing fixes", () => {
  test("#117-L3: mcpPost checks Origin before invoking request.body()", async (t) => {
    const core = await prepareCore(t);
    const handler = routes(core, keyAuthenticator(new Key(KEY)), (line) => assert.fail(line));
    let bodyCalled = false;
    const req: Request = {
      method: "POST",
      target: "/mcp",
      port: 8977,
      gone: new AbortController().signal,
      header(name) {
        const lower = name.toLowerCase();
        if (lower === "authorization") return `Bearer ${KEY}`;
        if (lower === "origin") return "http://evil.example";
        if (lower === "host") return "evil.example";
        return null;
      },
      async body() {
        bodyCalled = true;
        return Buffer.from('{"jsonrpc": "2.0", "id": 1, "method": "ping"}');
      },
    };
    const res = await handler(req);
    assert.equal(res.status, 403);
    assert.equal(bodyCalled, false);
    assert.equal((bodyOf(res)["error"] as { message: string }).message, "Origin not allowed");
  });

  test("#117-M1: prefixless A2A path /a2a/clip/ returns 404 when cli:clip exists", async (t) => {
    const core = await prepareCore(t);
    const handler = routes(core, keyAuthenticator(new Key(KEY)), (line) => assert.fail(line));

    assert.equal((await handler(request("GET", "/a2a/cli:clip/", { key: null }))).status, 200);
    assert.equal((await handler(request("GET", "/a2a/acp:acpx/", { key: null }))).status, 200);

    for (const path of ["/a2a/clip/", "/a2a/clip", "/a2a/clip/.well-known/agent-card.json", "/a2a/acpx/"]) {
      assert.equal((await handler(request("GET", path, { key: null }))).status, 404, `GET ${path}`);
      assert.equal((await handler(request("POST", path, { body: "{}" }))).status, 404, `POST ${path}`);
    }
  });

  test("#117-M3: oversized Content-Length with early EOF returns null from Exchange.body() and 413 on /mcp and /a2a/ (deterministic)", async (t) => {
    const core = await prepareCore(t);
    const routeHandler = routes(core, keyAuthenticator(new Key(KEY)), () => undefined);

    // Synchronize deterministically on Node's clientError -> exchange.breakOff(false) before calling body()/routes().
    for (const path of ["/", "/mcp", "/a2a/cli:clip/"]) {
      const broken = Promise.withResolvers<void>();
      let activeExchange: Exchange | null = null;
      let observedBody: Buffer | null | "unset" = "unset";
      const server = createServer({ requireHostHeader: false });
      Object.assign(server, { httpAllowHalfOpen: true });
      server.on("clientError", () => {
        activeExchange?.breakOff(false);
        broken.resolve();
      });
      server.on("request", (req, res) => {
        const exchange = new Exchange(req, res, { ...LIMITS, leftMs: 5000 });
        activeExchange = exchange;
        void (async () => {
          await broken.promise;
          if (path === "/") {
            observedBody = await exchange.body();
            await exchange.answer({ status: 200, headers: {}, text: JSON.stringify({ oversized: observedBody === null }) });
          } else {
            await exchange.answer(await routeHandler(exchange));
          }
        })();
      });
      await new Promise<void>((resolve) => server.listen({ port: 0, host: HOST }, resolve));
      t.after(() => new Promise<void>((resolve) => server.close(() => resolve())));
      const { port } = server.address() as AddressInfo;

      const raw = [
        `POST ${path} HTTP/1.1`,
        "Host: 127.0.0.1",
        `Authorization: Bearer ${KEY}`,
        `Content-Length: ${BODY_MAX + 1}`,
        "",
        "{}",
      ].join("\r\n");
      const resp = await rawExchange(port, raw, true);
      if (path === "/") {
        assert.match(resp, /^HTTP\/1\.1 200 /);
        assert.equal(observedBody, null);
      } else {
        assert.match(resp, /^HTTP\/1\.1 413 /, path);
      }
    }
  });

  test("loopback transport binds strictly to 127.0.0.1 (explicit bound address check)", async (t) => {
    assert.equal(HOST, "127.0.0.1");
    const core = await prepareCore(t);
    const ingress = await loopbackTransport(0, () => undefined).start(
      routes(core, keyAuthenticator(new Key(KEY)), () => undefined),
    );
    t.after(() => ingress.end());

    // Actual OS-reported bound address from server.address()
    assert.equal(ingress.host, "127.0.0.1");
    assert.notEqual(ingress.host, "0.0.0.0");
    assert.notEqual(ingress.host, "::");

    const resp = await rawExchange(ingress.port, "GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", true);
    assert.match(resp, /^HTTP\/1\.1 200 /);
    assert.match(resp, /"status": "ok"/);
  });
});
