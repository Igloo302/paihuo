/** Tests for the TS control-plane gate (/pause, /unpause) and SSE stream (/events). */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { request as httpRequest } from "node:http";
import { join } from "node:path";
import { test, type TestContext } from "node:test";

import { ControlPlane } from "../src/core/control-plane.ts";
import { writeSpeakers } from "./acp-help.ts";
import { talker, writeTargets } from "./cli-help.ts";
import { folder, until } from "./help.ts";
import { httpVectors, served } from "./http-help.ts";
import { Box, writeNodes } from "./node-help.ts";

interface SSEFrame {
  readonly event: string;
  readonly data: Record<string, unknown>;
}

function parseSSEBlock(block: string): SSEFrame | null {
  let event = "message";
  const dataLines: string[] = [];
  for (const raw of block.split(/\r?\n/)) {
    if (!raw || raw.startsWith(":")) continue;
    if (raw.startsWith("event:")) event = raw.slice(6).trim();
    else if (raw.startsWith("data:")) dataLines.push(raw.slice(5).trim());
  }
  if (dataLines.length === 0) return null;
  return { event, data: JSON.parse(dataLines.join("\n")) as Record<string, unknown> };
}

function askRaw(
  port: number,
  method: string,
  path: string,
  headers: Record<string, string>,
  body?: unknown,
): Promise<{ status: number; headers: Record<string, string | string[] | undefined>; text: string }> {
  return new Promise((resolve, reject) => {
    const raw = body === undefined ? undefined : JSON.stringify(body);
    const req = httpRequest(
      {
        host: "127.0.0.1",
        port,
        method,
        path,
        headers: raw === undefined ? headers : { "Content-Type": "application/json", ...headers },
      },
      (res) => {
        const chunks: Buffer[] = [];
        res.on("data", (chunk: Buffer) => chunks.push(chunk));
        res.on("end", () => {
          resolve({
            status: res.statusCode ?? 0,
            headers: res.headers,
            text: Buffer.concat(chunks).toString("utf8"),
          });
        });
      },
    );
    req.on("error", reject);
    if (raw !== undefined) req.write(raw);
    req.end();
  });
}

async function setupServer(t: TestContext) {
  const place = folder(t);
  writeSpeakers(place, { ok: 'open; while :; do say "RESULT: ok $line"; over; hear; done' }, httpVectors.a2a.acp as object[]);
  writeTargets(place, [
    talker("echo", 'echo "RESULT: echo $3"'),
    talker("sleep", 'sleep 10; echo "RESULT: slept"'),
    talker("hold", 'sleep 0.25; echo "RESULT: held"'),
  ]);
  const server = await served(t, { folder: place, env: { PAIHUO_SSE_KEEPALIVE_SEC: "0.1" } });
  const key = readFileSync(join(place, "api-key.txt"), "utf8").trim();
  const auth = { Authorization: `Bearer ${key}` };
  return { server, place, key, auth };
}

test("setPaused does not re-notify listeners when already in that state", () => {
  const control = new ControlPlane();
  let pauseCalls = 0;
  control.onPause(() => (pauseCalls += 1));
  control.setPaused(true);
  assert.equal(pauseCalls, 1);
  control.setPaused(true);
  assert.equal(pauseCalls, 1);
  let unpauseCalls = 0;
  control.onUnpause(() => (unpauseCalls += 1));
  control.setPaused(false);
  assert.equal(unpauseCalls, 1);
  control.setPaused(false);
  assert.equal(unpauseCalls, 1);
});

test("node-prefixed /start validates locally while paused", async (t) => {
  const { server, place, auth } = await setupServer(t);
  const box = await Box.listening(t);
  writeNodes(place, { box });

  const p = await askRaw(server.port, "POST", "/pause", auth, {});
  assert.equal(p.status, 200);

  assert.equal((await askRaw(server.port, "POST", "/start", auth, { target: "box/cli:echo" })).status, 400);
  assert.equal(
    (await askRaw(server.port, "POST", "/start", auth, { target: "box/cli:echo", text: "x", run: "" })).status,
    400,
  );
  assert.equal(
    (await askRaw(server.port, "POST", "/start", auth, { target: "box/cli:echo", text: "x", model: 123 })).status,
    400,
  );

  const ok = await askRaw(server.port, "POST", "/start", auth, { target: "box/cli:echo", text: "ok" });
  assert.equal(ok.status, 503);
  assert.equal((JSON.parse(ok.text) as { code: string }).code, "dispatch_paused");
});

test("pause gate validates auth/input, updates /health, blocks new starts, and keeps reads/stops working", async (t) => {
  const { server, auth } = await setupServer(t);

  assert.equal((await askRaw(server.port, "POST", "/pause", {})).status, 401);
  assert.equal((await askRaw(server.port, "POST", "/unpause", { Authorization: "Bearer wrong" })).status, 401);

  const h0 = JSON.parse((await askRaw(server.port, "GET", "/health", {})).text) as { paused: boolean };
  assert.equal(h0.paused, false);

  const bad = await askRaw(server.port, "POST", "/pause", auth, { paused: "yes" });
  assert.equal(bad.status, 400);

  const slow = JSON.parse((await askRaw(server.port, "POST", "/start", auth, { target: "cli:sleep", text: "wait" })).text) as { sid: string };
  assert.ok(slow.sid);

  const p1 = await askRaw(server.port, "POST", "/pause", auth, {});
  assert.deepEqual([p1.status, JSON.parse(p1.text)], [200, { paused: true }]);
  assert.equal((JSON.parse((await askRaw(server.port, "GET", "/health", {})).text) as { paused: boolean }).paused, true);

  const blocked = await askRaw(server.port, "POST", "/start", auth, { target: "cli:echo", text: "blocked" });
  assert.equal(blocked.status, 503);
  assert.equal((JSON.parse(blocked.text) as { code: string }).code, "dispatch_paused");

  const blockedBatch = await askRaw(server.port, "POST", "/start", auth, { tasks: [{ target: "cli:echo", text: "b" }] });
  assert.equal(blockedBatch.status, 503);
  assert.equal((JSON.parse(blockedBatch.text) as { code: string }).code, "dispatch_paused");

  const mcpStart = await askRaw(server.port, "POST", "/mcp", auth, {
    jsonrpc: "2.0",
    id: 1,
    method: "tools/call",
    params: { name: "start", arguments: { target: "cli:echo", text: "blocked-mcp" } },
  });
  const mcpStartResult = JSON.parse(mcpStart.text) as { result: { isError: boolean; content: [{ text: string }] } };
  assert.equal(mcpStartResult.result.isError, true);
  assert.equal((JSON.parse(mcpStartResult.result.content[0].text) as { code: string }).code, "dispatch_paused");

  // Reads and /stop stay available while paused.
  assert.equal((await askRaw(server.port, "GET", "/sessions", auth)).status, 200);
  assert.equal((await askRaw(server.port, "POST", "/stop", auth, { sid: slow.sid })).status, 200);

  const u1 = await askRaw(server.port, "POST", "/unpause", auth, {});
  assert.deepEqual([u1.status, JSON.parse(u1.text)], [200, { paused: false }]);
  const ok = await askRaw(server.port, "POST", "/start", auth, { target: "cli:echo", text: "after" });
  assert.equal(ok.status, 200);
});

test("invalid /start payloads return 400 while dispatch is paused", async (t) => {
  const { server, auth } = await setupServer(t);

  const p = await askRaw(server.port, "POST", "/pause", auth, {});
  assert.equal(p.status, 200);

  for (const body of [{}, { target: "cli:echo" }, { target: "cli:echo", text: "x", model: 123 }, { tasks: [] }]) {
    const res = await askRaw(server.port, "POST", "/start", auth, body);
    assert.equal(res.status, 400, JSON.stringify(body));
  }

  const single = await askRaw(server.port, "POST", "/start", auth, { target: "cli:echo", text: "ok" });
  assert.equal(single.status, 503);
  assert.equal((JSON.parse(single.text) as { code: string }).code, "dispatch_paused");

  const batch = await askRaw(server.port, "POST", "/start", auth, { tasks: [{ target: "cli:echo", text: "ok" }] });
  assert.equal(batch.status, 503);
  assert.equal((JSON.parse(batch.text) as { code: string }).code, "dispatch_paused");
});

test("GET /events enforces auth/Origin and streams snapshot, pause transitions, state updates, and keepalives", async (t) => {
  const { server, auth } = await setupServer(t);

  assert.equal((await askRaw(server.port, "GET", "/events?once=1", {})).status, 401);
  assert.equal((await askRaw(server.port, "GET", "/events?once=1", { ...auth, Origin: "https://evil.example" })).status, 403);

  const once = await askRaw(server.port, "GET", "/events?once=1", { ...auth, Origin: `http://127.0.0.1:${server.port}` });
  assert.equal(once.status, 200);
  assert.match(String(once.headers["content-type"]), /^text\/event-stream/);
  const first = parseSSEBlock(once.text);
  assert.equal(first?.event, "status");
  assert.equal(first?.data["reason"], "snapshot");
  assert.equal(first?.data["paused"], false);
  assert.deepEqual(
    new Set(Object.keys(first?.data ?? {})),
    new Set(["seq", "reason", "paused", "running", "attention", "failed", "ts"]),
  );

  const frames: SSEFrame[] = [];
  let sawKeepalive = false;
  let buffer = "";
  const req = httpRequest({ host: "127.0.0.1", port: server.port, method: "GET", path: "/events", headers: auth });
  const closed = new Promise<void>((resolve) => req.on("close", resolve));
  req.on("response", (res) => {
    assert.equal(res.statusCode, 200);
    res.setEncoding("utf8");
    res.on("data", (chunk: string) => {
      buffer += chunk;
      let idx = buffer.indexOf("\n\n");
      while (idx >= 0) {
        const block = buffer.slice(0, idx);
        buffer = buffer.slice(idx + 2);
        if (block.includes(": keepalive")) sawKeepalive = true;
        const parsed = parseSSEBlock(block);
        if (parsed !== null) frames.push(parsed);
        idx = buffer.indexOf("\n\n");
      }
    });
  });
  req.end();
  t.after(() => {
    req.destroy();
  });

  await until("initial snapshot", () => frames.length >= 1, 3000);
  await until("keepalive comment", () => sawKeepalive, 3000);
  await askRaw(server.port, "POST", "/pause", auth, { paused: true });
  await until("pause=true event", () => frames.some((f) => f.data["reason"] === "pause" && f.data["paused"] === true), 3000);
  await askRaw(server.port, "POST", "/unpause", auth, {});
  await until("pause=false event", () => frames.some((f) => f.data["reason"] === "pause" && f.data["paused"] === false), 3000);
  const started = JSON.parse((await askRaw(server.port, "POST", "/start", auth, { target: "cli:echo", text: "sse" })).text) as { sid: string };
  await askRaw(server.port, "GET", `/wait?sid=${started.sid}&timeout=5`, auth);
  await until("state event", () => frames.some((f) => f.data["reason"] === "state"), 3000);

  req.destroy();
  await closed;
  assert.equal(frames[0]?.data["reason"], "snapshot");
});

test("GET /events snapshot reflects loaded sessions after begin", async (t) => {
  const { server, auth } = await setupServer(t);
  await askRaw(server.port, "POST", "/start", auth, { target: "cli:sleep", text: "load" });

  const once = await askRaw(server.port, "GET", "/events?once=1", { ...auth, Origin: `http://127.0.0.1:${server.port}` });
  const frame = parseSSEBlock(once.text);
  assert.equal(frame?.event, "status");
  assert.ok(Number(frame?.data["running"]) >= 1);
});

test("GET /events delivers pause events after listener registration", async (t) => {
  const { server, auth } = await setupServer(t);
  const frames: SSEFrame[] = [];
  let buffer = "";
  const req = httpRequest({
    host: "127.0.0.1",
    port: server.port,
    method: "GET",
    path: "/events",
    headers: { ...auth, Origin: `http://127.0.0.1:${server.port}` },
  });
  t.after(() => req.destroy());
  const gotPause = new Promise<void>((resolve) => {
    req.on("response", (res) => {
      res.setEncoding("utf8");
      res.on("data", (chunk: string) => {
        buffer += chunk;
        let idx = buffer.indexOf("\n\n");
        while (idx >= 0) {
          const parsed = parseSSEBlock(buffer.slice(0, idx));
          buffer = buffer.slice(idx + 2);
          if (parsed !== null) frames.push(parsed);
          idx = buffer.indexOf("\n\n");
        }
        if (frames.some((f) => f.data["reason"] === "pause" && f.data["paused"] === true)) resolve();
      });
    });
  });
  req.end();
  await until("initial snapshot", () => frames.length >= 1, 3000);
  const snapshotSeq = Number(frames[0]?.data["seq"]);
  await askRaw(server.port, "POST", "/pause", auth, {});
  await gotPause;
  req.destroy();
  const pause = frames.find((f) => f.data["reason"] === "pause" && f.data["paused"] === true);
  assert.ok(pause);
  assert.ok(Number(pause?.data["seq"]) > snapshotSeq);
});

test("batch slot-wait budget freezes while dispatch is paused", async (t) => {
  const { server, auth } = await setupServer(t);
  const holds = await Promise.all(
    Array.from({ length: 4 }, async (_, index) => {
      const res = await askRaw(server.port, "POST", "/start", auth, { target: "cli:sleep", text: `hold-${index}` });
      return JSON.parse(res.text) as { sid: string };
    }),
  );

  const started = JSON.parse(
    (
      await askRaw(server.port, "POST", "/start", auth, {
        wait: false,
        tasks: [{ id: "t1", target: "cli:echo", text: "queued", timeout: 2 }],
      })
    ).text,
  ) as { run: string };

  await until("batch task is queued for a cli slot", async () => {
    const res = JSON.parse((await askRaw(server.port, "GET", `/wait?run=${started.run}&timeout=1`, auth)).text) as {
      sessions: { status: string }[];
    };
    return res.sessions[0]?.status === "queued";
  }, 5000);

  await askRaw(server.port, "POST", "/pause", auth, {});
  await new Promise((resolve) => setTimeout(resolve, 3500));

  const paused = JSON.parse((await askRaw(server.port, "GET", `/wait?run=${started.run}&timeout=1`, auth)).text) as {
    sessions: { status: string }[];
  };
  assert.equal(paused.sessions[0]?.status, "queued");

  await askRaw(server.port, "POST", "/unpause", auth, {});
  await askRaw(server.port, "POST", "/stop", auth, { sid: holds[0]?.sid });
  const done = JSON.parse((await askRaw(server.port, "GET", `/wait?run=${started.run}&timeout=10`, auth)).text) as {
    timed_out: boolean;
    sessions: { status: string }[];
  };
  assert.equal(done.timed_out, false);
  assert.deepEqual(done.sessions.map((s) => s.status), ["ok"]);
});

test("queued batch in places line stays queued when a cli slot frees during pause", async (t) => {
  const { server, auth } = await setupServer(t);
  const holds = await Promise.all(
    Array.from({ length: 4 }, async (_, index) => {
      const res = await askRaw(server.port, "POST", "/start", auth, { target: "cli:sleep", text: `hold-${index}` });
      return JSON.parse(res.text) as { sid: string };
    }),
  );

  const started = JSON.parse(
    (
      await askRaw(server.port, "POST", "/start", auth, {
        wait: false,
        tasks: [{ id: "t1", target: "cli:echo", text: "queued" }],
      })
    ).text,
  ) as { run: string };

  await until("batch task is queued for a cli slot", async () => {
    const res = JSON.parse((await askRaw(server.port, "GET", `/wait?run=${started.run}&timeout=1`, auth)).text) as {
      sessions: { status: string }[];
    };
    return res.sessions[0]?.status === "queued";
  }, 5000);

  await askRaw(server.port, "POST", "/pause", auth, {});
  await askRaw(server.port, "POST", "/stop", auth, { sid: holds[0]?.sid });

  const duringPause = JSON.parse((await askRaw(server.port, "GET", `/wait?run=${started.run}&timeout=1`, auth)).text) as {
    sessions: { status: string }[];
  };
  assert.equal(duringPause.sessions[0]?.status, "queued");

  await askRaw(server.port, "POST", "/unpause", auth, {});
  const done = JSON.parse((await askRaw(server.port, "GET", `/wait?run=${started.run}&timeout=10`, auth)).text) as {
    timed_out: boolean;
    sessions: { status: string; result?: string }[];
  };
  assert.equal(done.timed_out, false);
  assert.deepEqual(done.sessions.map((s) => s.status), ["ok"]);
  assert.match(String(done.sessions[0]?.result), /echo/);
});

test("accepted batch holds queued tasks while paused and resumes on unpause", async (t) => {
  const { server, auth } = await setupServer(t);
  const started = JSON.parse(
    (
      await askRaw(server.port, "POST", "/start", auth, {
        max_concurrent: 1,
        wait: false,
        tasks: [
          { id: "t1", target: "cli:sleep", text: "first" },
          { id: "t2", target: "cli:echo", text: "second" },
        ],
      })
    ).text,
  ) as { run: string };

  const runRows = async (): Promise<{ sid?: string | null; status: string; activity?: string }[]> => {
    const res = JSON.parse((await askRaw(server.port, "GET", `/wait?run=${started.run}&timeout=1`, auth)).text) as {
      sessions: { sid?: string | null; status: string; activity?: string }[];
    };
    return res.sessions;
  };

  await until("first task has begun", async () => {
    const sid = (await runRows())[0]?.sid;
    return typeof sid === "string" && sid !== "";
  }, 5000);

  await askRaw(server.port, "POST", "/pause", auth, {});
  const mid = await runRows();
  assert.equal(mid[1]?.status, "queued");
  assert.ok(mid[0]?.status === "running" || mid[0]?.activity === "processing");

  await askRaw(server.port, "POST", "/unpause", auth, {});
  await askRaw(server.port, "POST", "/stop", auth, { sid: mid[0]?.sid });
  const done = JSON.parse((await askRaw(server.port, "GET", `/wait?run=${started.run}&timeout=10`, auth)).text) as {
    timed_out: boolean;
    sessions: { status: string }[];
  };
  assert.equal(done.timed_out, false);
  assert.equal(done.sessions[1]?.status, "ok");
  assert.ok(done.sessions[0]?.status === "ok" || done.sessions[0]?.status === "failed");
});

test("A2A blocks new sessions when paused while allowing follow-ups on existing context", async (t) => {
  const { server, auth } = await setupServer(t);
  const first = await askRaw(server.port, "POST", "/a2a/acp:ok/", auth, {
    jsonrpc: "2.0",
    id: "1",
    method: "SendMessage",
    params: {
      message: { messageId: "m1", contextId: "ctx-keep", role: "ROLE_USER", parts: [{ text: "turn one" }] },
      configuration: { returnImmediately: false },
    },
  });
  assert.equal(first.status, 200);
  assert.equal((JSON.parse(first.text) as { error?: unknown }).error, undefined);

  await askRaw(server.port, "POST", "/pause", auth, {});

  const blocked = JSON.parse(
    (
      await askRaw(server.port, "POST", "/a2a/cli:echo/", auth, {
        jsonrpc: "2.0",
        id: "2",
        method: "message/send",
        params: {
          message: { kind: "message", messageId: "m2", role: "user", parts: [{ kind: "text", text: "blocked" }] },
          configuration: { blocking: true },
        },
      })
    ).text,
  ) as { error: { code: number; message: string } };
  assert.equal(blocked.error.code, -32603);
  assert.match(blocked.error.message, /dispatch paused/);

  const continued = JSON.parse(
    (
      await askRaw(server.port, "POST", "/a2a/acp:ok/", auth, {
        jsonrpc: "2.0",
        id: "3",
        method: "SendMessage",
        params: {
          message: { messageId: "m3", contextId: "ctx-keep", role: "ROLE_USER", parts: [{ text: "turn two" }] },
          configuration: { returnImmediately: false },
        },
      })
    ).text,
  ) as { error?: unknown; result: { task: { id: string } } };
  assert.equal(continued.error, undefined);
  assert.ok(continued.result.task.id.endsWith(".2"));
});
