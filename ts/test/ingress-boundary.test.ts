/** Tests for Transport/Ingress isolation, Authenticator, CallerIdentity, and #117 ingress fixes. */

import assert from "node:assert/strict";
import { writeFileSync } from "node:fs";
import { connect } from "node:net";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import type { Caller } from "../src/core/core.ts";
import { Key } from "../src/ingress/admit.ts";
import { routes } from "../src/ingress/http.ts";
import { HOST, LIMITS, listen, loopbackTransport } from "../src/ingress/listen.ts";
import { BODY_MAX, reply } from "../src/ingress/reply.ts";
import type { Handler, Reply, Request } from "../src/ingress/reply.ts";
import { CALLER_NAME_MAX, keyAuthenticator, sanitizeCallerName } from "../src/ingress/transport.ts";
import type { Authenticator, Ingress, Transport } from "../src/ingress/transport.ts";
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
  test("drives HTTP, MCP, and A2A routes identically without sockets", async (t) => {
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

    // /start validation
    const missingTarget = await ingress.send(request("POST", "/start", { body: '{"text": "hi"}' }));
    assert.equal(missingTarget.status, 400);
    assert.equal(bodyOf(missingTarget)["error"], "target required");

    const badJson = await ingress.send(request("POST", "/start", { body: "{" }));
    assert.equal(badJson.status, 400);
    assert.equal(bodyOf(badJson)["error"], "invalid json");

    // MCP initialize + ping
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
  test("inbox-scoped authenticator receives 403 on standard routes without touching Core", async (t) => {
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

    // Scoped inbox caller gets 403 across standard GET, POST, SSE, MCP, and A2A routes
    for (const [method, path, body] of [
      ["GET", "/targets", ""],
      ["GET", "/sessions", ""],
      ["GET", "/pending", ""],
      ["GET", "/show?sid=cli-1", ""],
      ["GET", "/wait?sid=cli-1", ""],
      ["GET", "/events", ""],
      ["POST", "/start", '{"target": "cli:clip", "text": "hi"}'],
      ["POST", "/start", "{}"],
      ["POST", "/pause", "{}"],
      ["POST", "/unpause", "{}"],
      ["POST", "/transcript", '{"sid": "cli-1"}'],
      ["GET", "/mcp", ""],
      ["DELETE", "/mcp", ""],
    ] as const) {
      const res = await ingress.send(request(method, path, { ...auth, body }));
      assert.equal(res.status, 403, `${method} ${path}`);
      assert.equal(bodyOf(res)["error"], "not allowed", `${method} ${path}`);
    }

    const mcp = await ingress.send(
      request("POST", "/mcp", { ...auth, body: '{"jsonrpc": "2.0", "id": 1, "method": "ping"}' }),
    );
    assert.equal(mcp.status, 403);
    assert.equal((bodyOf(mcp)["error"] as { message: string }).message, "not allowed");

    const a2a = await ingress.send(
      request("POST", "/a2a/cli:clip/", { ...auth, body: '{"jsonrpc": "2.0", "id": 1, "method": "ListTasks"}' }),
    );
    assert.equal(a2a.status, 200);
    const a2aErr = JSON.parse(await textOf(a2a)) as { error: { code: number; message: string } };
    assert.deepEqual(a2aErr.error, { code: -32600, message: "not allowed" });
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

  test("populates sanitized Caller.name when trustedProxy is explicitly enabled", async () => {
    const { core, seen } = spy();
    const auth = keyAuthenticator(new Key(KEY), { trustedProxy: { header: "Tailscale-User-Login" } });
    const handler = routes(core, auth, (line) => assert.fail(line));

    await handler(request("GET", "/sessions", { headers: { "Tailscale-User-Login": "  alice@example.com  " } }));
    await handler(
      request("POST", "/mcp", {
        headers: { "Tailscale-User-Login": "bob\r\nX-Injected: 1\x00\x1f" },
        body: '{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "targets", "arguments": {}}}',
      }),
    );
    await handler(request("GET", "/pending", { headers: { "Tailscale-User-Login": "  \r\n\t\x00  " } }));

    assert.equal(seen[0]?.[1].name, "alice@example.com");
    assert.equal(seen[1]?.[1].name, "bobX-Injected: 1");
    assert.equal(seen[2]?.[1].name, undefined);
    assert.equal("name" in (seen[2]?.[1] ?? {}), false);

    // Callback resolver + length cap + emoji safety
    const longName = "a".repeat(CALLER_NAME_MAX + 50);
    assert.equal(sanitizeCallerName(longName)?.length, CALLER_NAME_MAX);
    assert.equal(sanitizeCallerName("🎉".repeat(CALLER_NAME_MAX + 10)), "🎉".repeat(CALLER_NAME_MAX));
    assert.equal(sanitizeCallerName(" \u2028\u2029\x7f\x85 "), undefined);

    const cbAuth = keyAuthenticator(new Key(KEY), {
      trustedProxy: (req) => req.header("X-Verified-User"),
    });
    const cbDecision = cbAuth.authenticate(
      request("GET", "/targets", { headers: { "X-Verified-User": "  carol\n" } }),
      "/targets",
    );
    assert.equal(cbDecision.allowed, true);
    if (cbDecision.allowed) assert.equal(cbDecision.caller.name, "carol");
  });

  test("propagates trustedProxy Caller.name into A2A calls", async () => {
    const seenCallers: Caller[] = [];
    const fakeCore = {
      agent: async () => ({ remembers: false }),
      clientTasks: async (caller: Caller) => {
        seenCallers.push(caller);
        return {
          list: async () => ({ tasks: [], last: null, count: 0 }),
        };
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

  test("#117-M3: oversized Content-Length with early EOF returns null from Exchange.body() and 413 on /mcp and /a2a/", async (t) => {
    // 1. Direct Exchange.body() check when breakOff fires before body() is invoked
    let observedBody: Buffer | null | "unset" = "unset";
    const listener = await listen(
      0,
      async (req) => {
        await new Promise((resolve) => setTimeout(resolve, 40));
        observedBody = await req.body();
        return reply(200, { oversized: observedBody === null });
      },
      () => undefined,
      { ...LIMITS, leftMs: 5000 },
    );
    t.after(() => listener.end());

    const rawHead = `POST / HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: ${BODY_MAX + 1}\r\n\r\n{}`;
    const rawResp = await rawExchange(listener.port, rawHead, true);
    assert.match(rawResp, /^HTTP\/1\.1 200 /);
    assert.equal(observedBody, null);

    // 2. End-to-end 413 on /mcp and /a2a/cli:clip/ when EOF precedes body()
    const core = await prepareCore(t);
    const routeHandler = routes(core, keyAuthenticator(new Key(KEY)), () => undefined);
    const delayed = await loopbackTransport(0, () => undefined, { ...LIMITS, leftMs: 5000 }).start(async (req) => {
      await new Promise((resolve) => setTimeout(resolve, 40));
      return routeHandler(req);
    });
    t.after(() => delayed.end());

    for (const path of ["/mcp", "/a2a/cli:clip/"]) {
      const req = [
        `POST ${path} HTTP/1.1`,
        "Host: 127.0.0.1",
        `Authorization: Bearer ${KEY}`,
        `Content-Length: ${BODY_MAX + 1}`,
        "",
        "{}",
      ].join("\r\n");
      const resp = await rawExchange(delayed.port, req, true);
      assert.match(resp, /^HTTP\/1\.1 413 /, path);
    }
  });

  test("loopback transport remains bound strictly to 127.0.0.1", async (t) => {
    assert.equal(HOST, "127.0.0.1");
    const core = await prepareCore(t);
    const ingress = await loopbackTransport(0, () => undefined).start(
      routes(core, keyAuthenticator(new Key(KEY)), () => undefined),
    );
    t.after(() => ingress.end());

    const resp = await rawExchange(ingress.port, "GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n", true);
    assert.match(resp, /^HTTP\/1\.1 200 /);
    assert.match(resp, /"status": "ok"/);
  });
});
