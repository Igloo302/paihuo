import assert from "node:assert/strict";
import { connect, createServer } from "node:net";
import type { AddressInfo, Socket } from "node:net";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import type { Exchange } from "../src/ingress/exchange.ts";
import { DROP_MAX, LIMITS, listen } from "../src/ingress/listen.ts";
import type { Limits, Listener } from "../src/ingress/listen.ts";
import { BODY_MAX, refuse, reply } from "../src/ingress/reply.ts";
import type { Handler, Request } from "../src/ingress/reply.ts";
import { helper, until, workedMs } from "./help.ts";
import { ask, httpVectors } from "./http-help.ts";

const HEAD = "HTTP/1.1\r\nHost: x\r\n";

/** Answers with what it has got. */
const echo: Handler = async (request) => {
  const body = await request.body();
  const { method, target } = request;
  return reply(200, { method, target, size: body?.length ?? null, body: body?.toString().slice(0, 100) ?? null });
};

interface Running extends Listener {
  readonly said: string[];
  ask(bytes: string | Buffer, half?: boolean): ReturnType<typeof ask>;
}

async function serve(t: TestContext, handler: Handler, limits: Partial<Limits> = {}): Promise<Running> {
  const said: string[] = [];
  const server = await listen(0, handler, (line) => void said.push(line), limits);
  t.after(() => server.end());
  const { host, port, close, end } = server;
  return { host, port, close, end, said, ask: (bytes, half = false) => ask(port, bytes, { half }) };
}

type Told = { readonly status: number; readonly size?: number | null; readonly body?: string | null };

/** What echo() tells of a request. */
async function told(server: Running, bytes: string, half = false): Promise<Told> {
  const { status, body } = await server.ask(bytes, half);
  return { status, ...(JSON.parse(body) as object) };
}

/** Next to the date, those of every answer with this body. */
function headersOf(body: string): Record<string, string> {
  const type = "application/json; charset=utf-8";
  const all = { server: `paihuo/${httpVectors.version}`, "cache-control": "no-store", connection: "close" };
  return { ...all, "content-type": type, "content-length": String(Buffer.byteLength(body)) };
}

function open(t: TestContext, port: number): Socket {
  const socket = connect({ port, host: "127.0.0.1", allowHalfOpen: true });
  socket.on("error", () => undefined);
  t.after(() => socket.destroy());
  return socket;
}

test("the limits are those of the Python version", () => {
  const { BODY_MAX: most, A2A_DROP_MAX, ...seconds } = httpVectors.limits;
  assert.deepEqual([BODY_MAX, DROP_MAX], [most, A2A_DROP_MAX]);
  const due = [seconds.SOCKET_TIMEOUT_SEC, seconds.DROP_BODY_SEC, seconds.A2A_LAST_ANSWER_SEC];
  assert.deepEqual([LIMITS.silentMs, LIMITS.dropMs, LIMITS.endMs], due.map((time) => time * 1000));
});

describe("an answer", () => {
  test("says who has given it, and ends the connection", async (t) => {
    const server = await serve(t, async () => reply(200, { a: "\u6d3e" }, { Allow: "POST" }));
    const { status, headers, body } = await server.ask(`GET /x?y=1 ${HEAD}Connection: keep-alive\r\n\r\n`);
    const { date, ...others } = Object.fromEntries(headers);
    assert.equal(status, 200);
    assert.ok(Math.abs(Date.parse(date ?? "") - Date.now()) < 60_000, date);
    assert.deepEqual(others, { ...headersOf(body), allow: "POST" });
    assert.equal(body, '{"a": "\u6d3e"}');
    assert.deepEqual(server.said, ['127.0.0.1 - "GET /x?y=1 HTTP/1.1" 200 -']);
  });

  test("without a body has neither a length nor a type", async (t) => {
    const server = await serve(t, async () => ({ status: 204, headers: { "Cache-Control": "private" }, text: null }));
    const { status, headers, all } = await server.ask(`DELETE /mcp ${HEAD}\r\n`);
    assert.equal(status, 204);
    assert.deepEqual([headers.get("content-length"), headers.get("content-type")], [undefined, undefined]);
    assert.equal(headers.get("cache-control"), "private");
    assert.ok(all.endsWith("\r\n\r\n"));
  });

  test("an error becomes a 500, and only stderr tells more", async (t) => {
    const server = await serve(t, async () => {
      throw new Error("private detail");
    });
    const { status, body } = await server.ask(`GET / ${HEAD}\r\n`);
    assert.deepEqual([status, body], [500, '{"error": "internal error"}']);
    assert.match(server.said.join("\n"), /^Error: private detail\n +at .*listen\.test\.ts/m);
  });

  test("comes to a client that has nothing more to say", async (t) => {
    const slow: Handler = async (request) => {
      await new Promise((resolve) => setTimeout(resolve, 100));
      return reply(200, { gone: request.gone.aborted });
    };
    const server = await serve(t, slow);
    assert.equal((await server.ask(`GET / ${HEAD}\r\n`, true)).body, '{"gone": false}');
  });

  test("comes to it also after a while, and nothing before it that is not in HTTP/1.1", async (t) => {
    const { promise: isTime, resolve: answer } = Promise.withResolvers<void>();
    const server = await serve(t, async () => {
      await isTime;
      return reply(200, {});
    }, { leftMs: 50 });
    // Nobody is asked who has not closed anything.
    const [old, whole] = [server.ask("GET / HTTP/1.0\r\n\r\n", true), server.ask(`GET / ${HEAD}\r\n`)];
    const socket = open(t, server.port);
    let now = "";
    const ended = new Promise((resolve) => socket.on("data", (piece) => (now += piece)).on("end", resolve));
    socket.end(`GET / ${HEAD}\r\n`);
    // Every client of HTTP/1.1 has to skip the first ones. That is how paihuo sees that it is there.
    const looks = "HTTP/1.1 100 Continue\r\n\r\n".repeat(2);
    await until("paihuo has looked for it twice", () => now.length >= looks.length);
    await new Promise((resolve) => setTimeout(resolve, 200)); // There is no third time.
    answer();
    await ended;
    assert.ok(now.startsWith(looks));
    for (const all of [now.slice(looks.length), (await old).all, (await whole).all]) assert.match(all, /^HTTP\/1\.1 200 OK\r\n[^]*\r\n\r\n\{\}$/);
  });

  test("comes whole to one that reads it slowly after its last word", async (t) => {
    const text = "x".repeat(20_000_000);
    const server = await serve(t, async () => reply(200, text), { leftMs: 50 });
    const socket = open(t, server.port);
    socket.end(`GET / ${HEAD}\r\n`);
    await new Promise((resolve) => setTimeout(resolve, 300)); // Most of it has to wait for us.
    let all = "";
    for await (const piece of socket.setEncoding("latin1")) all += piece as string;
    assert.ok(all.endsWith(`\r\n\r\n"${text}"`), `${all.length}`);
    assert.ok(!all.includes("100 Continue"));
  });

  test("to many at once", async (t) => {
    const server = await serve(t, echo);
    const bytes = (n: number): string => `POST /${n} ${HEAD}Content-Length: 3\r\n\r\n${100 + n}`;
    const all = await Promise.all(Array.from({ length: 200 }, (_, n) => told(server, bytes(n))));
    assert.deepEqual(all.map(({ body }) => body), all.map((_, n) => String(100 + n)));
  });
});

/** An answer that says `text` after so many milliseconds, and never with -1. */
const takesTime = (ms: number, text = '{"a": 1}'): Handler => async () => {
  const later = ms < 0 ? new Promise<string>(() => undefined) : new Promise<string>((resolve) => setTimeout(() => resolve(text), ms));
  return { status: 200, headers: { Allow: "x" }, text: null, later };
};

describe("an answer that may take its time", () => {
  test("is like any other if it is there soon", async (t) => {
    const server = await serve(t, takesTime(20));
    const { status, headers, body } = await server.ask(`POST / ${HEAD}\r\n`);
    const { date: _, ...others } = Object.fromEntries(headers);
    assert.deepEqual([status, body, others], [200, '{"a": 1}', { ...headersOf(body), allow: "x" }]);
    assert.deepEqual(server.said, ['127.0.0.1 - "POST / HTTP/1.1" 200 -']);
  });

  test("begins with spaces if it is not, so that nobody takes its silence for the end", async (t) => {
    const asked: Request[] = [];
    const slow: Handler = (request) => {
      asked.push(request);
      return takesTime(500)(request);
    };
    const server = await serve(t, slow, { aliveMs: 50, silentMs: 200, leftMs: 10 });
    const [now, old, half] = await Promise.all([server.ask(`POST / ${HEAD}\r\n`), server.ask("POST / HTTP/1.0\r\n\r\n"), server.ask(`POST / ${HEAD}\r\n`, true)]);
    const { date: _, ...others } = Object.fromEntries(now.headers);
    const { "content-length": __, ...due } = headersOf("");
    assert.deepEqual([now.status, others], [200, { ...due, allow: "x", "transfer-encoding": "chunked" }]);
    // Each space is a piece of its own, and the last one says that nothing is missing.
    assert.match(now.all, /\r\n\r\n(?:1\r\n \r\n)+8\r\n\{"a": 1\}\r\n0\r\n\r\n$/);
    assert.match(now.body, /^ +\{"a": 1\}$/);
    assert.match(old.all, /^HTTP\/1\.1 200 OK\r\n(?![^]*(?:chunked|Content-Length))[^]*\r\n\r\n +\{"a": 1\}$/);
    assert.match(half.all, /^(?:HTTP\/1\.1 100 Continue\r\n\r\n){0,2}HTTP\/1\.1 200 OK\r\n[^]*8\r\n\{"a": 1\}\r\n0\r\n\r\n$/);
    assert.equal(server.said.length, 3);
    await server.end();
    assert.deepEqual(asked.map(({ port, gone }) => [port, gone.aborted]), Array(3).fill([server.port, false])); // They have got all of it.
    // Whoever is looked for only when its answer has begun gets nothing in between that is no part of it.
    const late = await serve(t, takesTime(500), { aliveMs: 50, leftMs: 200 });
    assert.match((await late.ask(`POST / ${HEAD}\r\n`, true)).body, /^ +\{"a": 1\}$/);
  });

  test("whose client leaves is waited for no longer", async (t) => {
    const asked: Request[] = [];
    const server = await serve(t, async (request) => {
      asked.push(request);
      const later = new Promise<string>((_, reject) => request.gone.addEventListener("abort", () => reject(request.gone.reason)));
      return { status: 200, headers: {}, text: null, later };
    }, { aliveMs: 50, endMs: 20_000 });
    const [early, late] = [open(t, server.port), open(t, server.port)];
    late.write(`POST / ${HEAD}\r\n`);
    await new Promise((resolve) => late.once("data", resolve)); // The first space.
    early.write(`POST / ${HEAD}\r\n`);
    await until("both are there", () => asked.length === 2);
    for (const socket of [early, late]) socket.resetAndDestroy();
    await until("it is noticed", () => asked.every(({ gone }) => gone.aborted));
    const began = performance.now();
    await server.end();
    assert.ok(performance.now() - began < 5000);
    assert.ok(server.said.length <= 2 && server.said.every((line) => line.endsWith(" 200 -")), server.said.join("\n"));
  });

  test("is cut off if it never comes at the end of paihuo, and else waited for", async (t) => {
    const server = await serve(t, async (request) => (await takesTime(request.target === "/never" ? -1 : 400)(request)), { aliveMs: 50, endMs: 2000 });
    const both = [server.ask(`POST /soon ${HEAD}\r\n`), server.ask(`POST /never ${HEAD}\r\n`)];
    await new Promise((resolve) => setTimeout(resolve, 150));
    await server.end();
    const [soon, never] = await Promise.all(both);
    assert.match(soon?.all ?? "", /\{"a": 1\}\r\n0\r\n\r\n$/);
    assert.match(never?.all ?? "", /\r\n\r\n(?:1\r\n \r\n)+$/); // Without the last piece its client sees that something is missing.
  });

  test("that fails is an error, or is cut off if it has begun", async (t) => {
    const fails = (ms: number): Handler => async () => {
      return { status: 200, headers: {}, text: null, later: new Promise((_, reject) => setTimeout(() => reject(new Error("private detail")), ms)) };
    };
    const [early, late] = [await serve(t, fails(0), { aliveMs: 5000 }), await serve(t, fails(200), { aliveMs: 50 })];
    const { status, body } = await early.ask(`POST / ${HEAD}\r\n`);
    assert.deepEqual([status, body], [500, '{"error": "internal error"}']);
    assert.match((await late.ask(`POST / ${HEAD}\r\n`)).all, /\r\n\r\n(?:1\r\n \r\n)+$/);
    for (const { said } of [early, late]) assert.match(said.join("\n"), /^Error: private detail$/m);
  });
});

test("a header is the first of its name, in any case, as its bytes came", async (t) => {
  let found: (string | null)[] = [];
  const server = await serve(t, async (request) => {
    found = ["origin", "Authorization", "X-A", "x-none", "x-empty", "x-b"].map((name) => request.header(name));
    return reply(200, {});
  });
  const lines = ["Origin: a", "origin: b", "authorization: \xc3\xa9", "x-a:  1 ", "X-A: 2", "X-C: x-b", "X-Empty:", "X-B: 3"];
  await server.ask(`GET / HTTP/1.1\r\n${lines.join("\r\n")}\r\n\r\n`);
  assert.deepEqual(found, ["a", "\xc3\xa9", "1", null, "", "3"]); // And not what comes after a value like it.
});

describe("a body", () => {
  test("with a length, in chunks, in small pieces, and none", async (t) => {
    const server = await serve(t, echo);
    const chunked = `POST / ${HEAD}Transfer-Encoding: chunked\r\n\r\n`;
    const tiny = "1;x=y\r\na\r\n".repeat(50_000);
    for (const [bytes, size] of [
      [`POST / ${HEAD}Content-Length: 5\r\n\r\nhello`, 5],
      [`POST / ${HEAD}Content-Length: 0\r\n\r\n`, 0],
      [`POST / ${HEAD}\r\n`, 0],
      [`${chunked}2\r\nhe\r\n3;a=b\r\nllo\r\n0\r\nTrailer: x\r\n\r\n`, 5],
      [`${chunked}0\r\n\r\n`, 0],
      [`${chunked}${tiny}0\r\n\r\n`, 50_000],
      [`GET / ${HEAD}Content-Length: 5\r\n\r\nhello`, 5],
    ] as const) {
      const { status, size: found } = await told(server, bytes);
      assert.deepEqual([status, found], [200, size], bytes.slice(0, 80));
    }
  });

  test("with the largest size, and one byte more", async (t) => {
    const server = await serve(t, echo);
    for (const [size, found] of [[BODY_MAX, BODY_MAX], [BODY_MAX + 1, null]] as const) {
      const body = "x".repeat(size);
      assert.equal((await told(server, `POST / ${HEAD}Content-Length: ${size}\r\n\r\n${body}`)).size, found);
      const pieces = `1\r\nx\r\n${(size - 1).toString(16)}\r\n${body.slice(1)}\r\n0\r\n\r\n`;
      assert.equal((await told(server, `POST / ${HEAD}Transfer-Encoding: chunked\r\n\r\n${pieces}`)).size, found);
    }
  });

  test("that is far too large is not waited for, and the client still sees the answer", async (t) => {
    const server = await serve(t, echo);
    const size = 30_000_000;
    assert.equal((await told(server, `POST / ${HEAD}Content-Length: ${size}\r\n\r\n${"x".repeat(size)}`)).size, null);
    // The rest never comes.
    const part = `POST / ${HEAD}Content-Length: ${size}\r\n\r\n${"x".repeat(11_000_000)}`;
    assert.equal((await told(server, part)).size, null);
  });

  test("that is cut off is what has come, and nothing if it was in chunks", async (t) => {
    const server = await serve(t, echo);
    const chunked = `POST / ${HEAD}Transfer-Encoding: chunked\r\n\r\n`;
    for (const [bytes, body] of [
      [`POST / ${HEAD}Content-Length: 10\r\n\r\nhello`, "hello"],
      [`${chunked}2\r\nhe\r\n5\r\nllo`, ""],
      [`${chunked}2\r\nhe\r\n`, ""],
      [`${chunked}2\r\nhe\r\nzz\r\nllo\r\n0\r\n\r\n`, ""],
      [`${chunked}2\r\nhello\r\n0\r\n\r\n`, ""],
      [`${chunked}2\nhe\n0\n\n`, ""],
    ] as const) {
      const { status, body: found } = await told(server, bytes, true);
      assert.deepEqual([status, found], [200, body], bytes);
    }
    // Not only at the end of the connection.
    assert.equal((await told(server, `${chunked}zz\r\n`)).body, "");
    // One that was announced as too large is that, however little of it has come.
    assert.equal((await told(server, `POST / ${HEAD}Content-Length: ${BODY_MAX + 1}\r\n\r\n{}`, true)).size, null);
  });

  test("that had to wait is taken as soon as the answer is out", async (t) => {
    const server = await serve(t, async () => {
      await new Promise((resolve) => setTimeout(resolve, 200)); // Node stops reading when it has enough.
      return refuse(401, "unauthorized");
    }, { dropMs: 5000 });
    const began = performance.now();
    const { status } = await server.ask(`POST / ${HEAD}Content-Length: 5000000\r\n\r\n${"x".repeat(5_000_000)}`);
    const took = performance.now() - began;
    assert.ok(status === 401 && took < 4000, `${status} ${took}`);
  });

  test("nobody has asked for does no harm", async (t) => {
    const server = await serve(t, async () => refuse(401, "unauthorized"));
    for (let turn = 0; turn < 10; turn += 1) {
      const { status, body } = await server.ask(`POST / ${HEAD}Content-Length: 900000\r\n\r\n${"x".repeat(900_000)}`);
      assert.deepEqual([status, body], [401, '{"error": "unauthorized"}']);
    }
  });

  test("the answer may come before it, and the end of the answer too", async (t) => {
    const server = await serve(t, async () => refuse(401, "unauthorized"), { dropMs: 1200 });
    const early = async (length: string): Promise<void> => {
      const socket = open(t, server.port);
      let answer = "";
      socket.on("data", (piece) => (answer += piece));
      const ended = new Promise((resolve) => socket.on("end", resolve));
      const began = performance.now();
      socket.write(`POST / ${HEAD}${length}\r\n\r\n`);
      await ended;
      assert.ok(performance.now() - began < 1000);
      assert.ok(answer.endsWith('\r\n\r\n{"error": "unauthorized"}'), answer);
      assert.equal(socket.write("0"), true); // It still listens, but not for long.
      await new Promise((resolve) => setTimeout(resolve, 2500));
      let count = 0;
      await until("the server has given up", () => {
        if (!socket.destroyed) count += Number(socket.write("0"));
        return socket.destroyed;
      });
      assert.ok(count < 8, `${count}`); // With all of the body it would have ended, too.
    };
    await Promise.all([early("Content-Length: 10"), early("Transfer-Encoding: chunked")]);
  });
});

test("a client that never ends its body does not keep the connection, however busy it is", async (t) => {
  const server = await serve(t, async () => refuse(401, "unauthorized"), { silentMs: 700, dropMs: 600 });
  const socket = open(t, server.port);
  socket.resume().write(`POST / ${HEAD}Content-Length: 1000000\r\n\r\n`);
  const began = performance.now();
  const timer = setInterval(() => socket.write("x"), 50);
  await until("the server has given up", () => socket.destroyed);
  clearInterval(timer);
  const took = performance.now() - began;
  assert.ok(took > 600 && took < 5000, `${took}`);
});

/** Sends the first text, and then the second one for ever. It never closes its half. */
const FLOOD = `
const [port, first, again] = process.argv.slice(1);
const socket = require("node:net").connect({ port, host: "127.0.0.1", allowHalfOpen: true });
const piece = Buffer.from(again.repeat(10_000));
const more = () => { while (socket.write(piece)); };
socket.on("drain", more).on("error", () => undefined).resume().write(first);
more();`;

describe("a client that never stops sending", () => {
  let count = 0;
  const slowly: Handler = async (request) => {
    count += 1;
    if (request.target === "/read") return reply(200, { size: (await request.body())?.length ?? null });
    await new Promise((resolve) => setTimeout(resolve, request.target === "/slow" ? 400 : 0));
    return reply(200, {});
  };
  const BYTE = "1\r\nx\r\n";

  /** How long 20 questions of others take while it sends, and how much of that we have worked. */
  async function next(t: TestContext, first: string, again: string): Promise<{ readonly took: number; readonly worked: number }> {
    const server = await serve(t, slowly);
    const before = count;
    const client = helper(t, process.execPath, ["-e", FLOOD, String(server.port), first, again]);
    await until("its first words are here", () => count > before || server.said.length > 0, 30_000);
    const [began, workedBefore] = [performance.now(), workedMs()];
    for (let turn = 0; turn < 20; turn += 1) assert.equal((await server.ask(`GET / ${HEAD}\r\n`)).status, 200);
    const [took, worked] = [performance.now() - began, workedMs() - workedBefore];
    await client.end();
    return { took, worked };
  }

  test("keeps nobody else waiting", async (t) => {
    const chunked = "HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n";
    for (const [first, again] of [
      [`POST /dropped ${chunked}`, BYTE], // For each of these bytes Node would call us.
      [`POST /read ${chunked}`, BYTE],
      [`GET /slow ${HEAD}\r\n`, `GET / ${HEAD}\r\n`], // And for each of these requests.
      ["nonsense\r\n\r\n", `GET / ${HEAD}\r\n`],
    ] as const) {
      const { took, worked } = await next(t, first, again);
      assert.ok(worked < 5000 && took < 30_000, `${first}: ${took}, ${worked}`); // The computer may have more to do.
    }
  });

  test("has a body that is too large, however little of it is data", async (t) => {
    const server = await serve(t, slowly);
    const chunks = BYTE.repeat(DROP_MAX / BYTE.length + 20_000); // 1.7 MB of data.
    const bytes = `POST /read ${HEAD}Transfer-Encoding: chunked\r\n\r\n${chunks}`;
    assert.equal((await told(server, bytes)).size, null);
    // Many small ones may be all right. How many are too many depends on how Node joins them.
    const some = `POST /read ${HEAD}Transfer-Encoding: chunked\r\n\r\n${BYTE.repeat(20_000)}0\r\n\r\n`;
    assert.equal((await told(server, some)).size, 20_000);
  });
});

test("a body that has been cut off before anybody asks for it is empty", async (t) => {
  const server = await serve(t, async (request) => {
    await new Promise((resolve) => setTimeout(resolve, 200));
    return reply(200, { size: (await request.body())?.length ?? null });
  });
  const { status, body } = await server.ask(`POST / ${HEAD}Content-Length: 10\r\n\r\nhello`, true);
  assert.deepEqual([status, body], [200, '{"size": 0}']);
});

describe("a client that is silent", () => {
  test("is dropped, wherever it stops", async (t) => {
    let count = 0;
    const server = await serve(t, async (request) => {
      count += 1;
      return reply(200, { size: (await request.body())?.length ?? null });
    }, { silentMs: 300 });
    for (const bytes of ["", "GET / HT", `GET / ${HEAD}`, `POST / ${HEAD}Content-Length: 10\r\n\r\nhello`]) {
      const began = performance.now();
      const { all } = await server.ask(bytes);
      assert.equal(all, "", bytes);
      const took = performance.now() - began;
      assert.ok(took > 200 && took < 5000, `${took}`);
    }
    assert.equal(count, 1);
    assert.deepEqual(server.said, []); // Nobody has got an answer.
  });

  test("and so is one that sends a little now and then, but never all of it", async (t) => {
    const bodies: unknown[] = [];
    const server = await serve(t, async (request) => {
      if (request.target !== "/") await new Promise((resolve) => setTimeout(resolve, 2500));
      if (request.target !== "/slow") bodies.push(await request.body());
      return reply(200, {});
    }, { requestMs: 600 });
    const drip = async (first: string): Promise<string> => {
      const socket = open(t, server.port);
      let answer = "";
      const ended = new Promise((resolve) => socket.on("data", (piece) => (answer += piece)).on("end", resolve));
      socket.write(first);
      const timer = setInterval(() => socket.write("x"), 50);
      await ended;
      clearInterval(timer);
      return `${answer.slice(9, 12)} ${answer.slice(answer.indexOf("\r\n\r\n") + 4)}`;
    };
    const long = `${HEAD}Content-Length: 1000\r\n\r\n`;
    const starts = ["GET / HTTP/1.1\r\nA: ", `POST / ${long}`, `POST /later ${long}`, `GET /slow ${long}`];
    const late = '408 {"error": "the request took too long"}';
    // The last one needs nothing more from its client, and takes its time by itself.
    assert.deepEqual(await Promise.all(starts.map(drip)), [late, late, late, "200 {}"]);
    assert.deepEqual(bodies, []); // Half a body is not acted on.
  });

  test("but one that waits for its answer is not", async (t) => {
    const server = await serve(t, async (request) => {
      if (request.method === "POST") await request.body();
      await new Promise((resolve) => setTimeout(resolve, 1000));
      return reply(200, {});
    }, { silentMs: 200 });
    for (const [method, more] of [["GET", ""], ["POST", "{}"], ["GET", "{}"], ["GET", "{"]] as const) {
      const length = more === "" ? "" : "Content-Length: 2\r\n";
      assert.equal((await server.ask(`${method} / ${HEAD}${length}\r\n${more}`)).status, 200, `${method} ${more}`);
    }
  });

  test("nor does one keep an answer that it does not read", async (t) => {
    const text = "x".repeat(30_000_000);
    const unread = async (handler: Handler): Promise<void> => {
      let isOver = false;
      const server = await serve(t, (request) => {
        void (request as Exchange).over.then(() => (isOver = true));
        return handler(request);
      }, { silentMs: 1000, aliveMs: 20 });
      const socket = open(t, server.port);
      socket.pause();
      socket.write(`GET / ${HEAD}\r\n`);
      await until("the answer has begun", () => server.said.length > 0);
      await until("the server has given up", () => isOver);
      let size = 0;
      await new Promise<void>((resolve) => {
        socket.on("data", (piece) => (size += piece.length)).resume();
        socket.on("close", () => resolve()).on("end", () => socket.end());
      });
      assert.ok(size < text.length, `${size}`);
    };
    await Promise.all([unread(async () => reply(200, { text })), unread(takesTime(100, text))]);
  });
});

describe("a client that leaves", () => {
  test("ends the wait for its answer, and nothing is said of it", async (t) => {
    let asked: Request | null = null;
    const server = await serve(t, async (request) => {
      asked = request;
      await new Promise((_, reject) => request.gone.addEventListener("abort", () => reject(request.gone.reason)));
      return reply(200, {});
    });
    const socket = open(t, server.port);
    socket.write(`GET / ${HEAD}\r\n`);
    await until("the request is there", () => asked !== null);
    assert.equal((asked as Request | null)?.gone.aborted, false);
    socket.resetAndDestroy();
    await until("it is noticed", () => (asked as Request | null)?.gone.aborted === true);
    await new Promise((resolve) => setTimeout(resolve, 50));
    assert.deepEqual(server.said, []);
  });

  test("is noticed also if it closes its connection like everybody", async (t) => {
    const asked: Request[] = [];
    const server = await serve(t, (request) => {
      asked.push(request);
      return new Promise((_, reject) => request.gone.addEventListener("abort", () => reject(request.gone.reason)));
    });
    // Until we write to it, it looks the same as one that has only nothing more to say.
    for (const bytes of [`GET / ${HEAD}\r\n`, `POST / ${HEAD}Content-Length: 2\r\n\r\n{}`]) {
      const socket = connect({ port: server.port, host: "127.0.0.1" });
      await new Promise<void>((resolve) => socket.write(bytes, () => resolve()));
      socket.destroy();
    }
    await until("both are there", () => asked.length === 2);
    const [get, post] = asked;
    assert.ok(get !== undefined && post !== undefined);
    assert.equal((await post.body())?.length, 2);
    await until("it is noticed", () => get.gone.aborted && post.gone.aborted);
    assert.deepEqual(server.said, []);
  });

  test("in the middle of its body leaves nothing behind", async (t) => {
    let error: unknown = null;
    const server = await serve(t, async (request) => {
      try {
        await request.body();
      } catch (reason) {
        error = reason;
        throw reason;
      }
      return reply(200, {});
    });
    const socket = open(t, server.port);
    socket.write(`POST / ${HEAD}Content-Length: 10\r\n\r\nhe`);
    await new Promise((resolve) => setTimeout(resolve, 100));
    socket.resetAndDestroy();
    await until("it is noticed", () => error !== null);
    assert.deepEqual(server.said, []);
    assert.equal((await server.ask(`POST / ${HEAD}\r\n`)).status, 200);
  });
});

describe("one connection, one request", () => {
  test("what comes after it is not read", async (t) => {
    const seen: string[] = [];
    const server = await serve(t, async (request) => {
      seen.push(request.target);
      await new Promise((resolve) => setTimeout(resolve, 20));
      return reply(200, { target: request.target, body: String(await request.body()) });
    });
    for (const more of [`GET /two ${HEAD}\r\n`, `CONNECT x:1 ${HEAD}\r\n`, "GARBAGE", "\r\n", "{}"]) {
      const { status, body, all } = await server.ask(`POST /one ${HEAD}Content-Length: 2\r\n\r\nhi${more}`);
      assert.deepEqual([status, body], [200, '{"target": "/one", "body": "hi"}'], more);
      assert.equal(all.split("HTTP/1.1 ").length, 2);
    }
    assert.deepEqual(seen, ["/one", "/one", "/one", "/one", "/one"]);
  });
});

describe("what is no request of ours", () => {
  test("gets an answer in JSON all the same", async (t) => {
    const server = await serve(t, echo);
    for (const [bytes, status, error] of [
      ["nonsense\r\n\r\n", 400, /^bad request: /],
      ["\x16\x03\x01\x02\x00\x01\x00\x01\xfc\x03\x03", 400, /^bad request: /],
      ["GET / HTTP/1.1\r\nno colon\r\n\r\n", 400, /^bad request: /],
      ["GET /\xc3\xa9 HTTP/1.1\r\n\r\n", 400, /^bad request: /],
      ["GET /a b HTTP/1.1\r\n\r\n", 400, /^bad request: /],
      [`POST / ${HEAD}Content-Length: 2\r\nTransfer-Encoding: chunked\r\n\r\n`, 400, /^bad request: /],
      [`POST / ${HEAD}Content-Length: x\r\n\r\n`, 400, /^bad request: /],
      ["TEA / HTTP/1.1\r\n\r\n", 501, /^Unsupported method \('TEA'\)$/],
      ["get / HTTP/1.1\r\n\r\n", 501, /^Unsupported method \('get'\)$/],
      ["CONNECT x:1 HTTP/1.1\r\n\r\n", 501, /^Unsupported method \('CONNECT'\)$/],
      ["GET / HTTP/2.0\r\n\r\n", 505, /^Invalid HTTP version \(2\.0\)$/],
      ["GET /\r\n\r\n", 400, /^bad request: no HTTP version$/],
      ["GET / HTTP/3.0\r\n\r\n", 505, /^Invalid HTTP version \(3\.0\)$/],
      ["PRI * HTTP/2.0\r\n\r\nSM\r\n\r\n", 505, /^Invalid HTTP version \(2\.0\)$/],
      [`GET / HTTP/1.1\r\nA: ${"x".repeat(65_532)}\r\n\r\n`, 431, /^a header is too long$/], // 65,537 bytes.
      [`GET / HTTP/1.1\r\n${"a".repeat(60_000)}: ${"x".repeat(60_000)}\r\n\r\n`, 431, /^a header is too long$/],
      [`GET /${"x".repeat(65_600)} HTTP/1.1\r\n\r\n`, 414, /^the address is too long$/],
      [`GET / HTTP/1.1\r\n${"A: b\r\n".repeat(100)}\r\n`, 431, /^too many headers$/],
      [`GET / HTTP/1.1\r\n${"A: b\r\n".repeat(20_000)}\r\n`, 431, /^too many headers$/],
      [`GET / HTTP/1.1\r\nA: ${"x".repeat(3_000_000)}\r\n\r\n`, 431, /^the headers are too large$/],
    ] as const) {
      const { status: found, headers, body } = await server.ask(bytes);
      assert.equal(found, status, bytes.slice(0, 60));
      assert.match((JSON.parse(body) as { error: string }).error, error);
      const { date = "", ...others } = Object.fromEntries(headers);
      assert.ok(!Number.isNaN(Date.parse(date)));
      assert.deepEqual(others, headersOf(body));
    }
  });

  test("what is a little odd is taken", async (t) => {
    const server = await serve(t, echo);
    for (const bytes of [
      "GET / HTTP/1.1\r\n\r\n", // Without Host.
      "GET / HTTP/1.0\r\n\r\n",
      "\r\nGET / HTTP/1.1\r\n\r\n",
      `GET / HTTP/1.1\r\n${"A: b\r\n".repeat(99)}\r\n`,
      `GET / HTTP/1.1\r\nA: ${"x".repeat(65_531)}\r\n\r\n`,
      `GET /${"x".repeat(65_000)} HTTP/1.1\r\n\r\n`,
      `GET / ${HEAD}Connection: Upgrade\r\nUpgrade: websocket\r\n\r\n`,
      `POST / ${HEAD}Expect: tea\r\nContent-Length: 0\r\n\r\n`,
      `OPTIONS * ${HEAD}\r\n`,
    ]) {
      assert.equal((await server.ask(bytes)).status, 200, bytes.slice(0, 60));
    }
  });

  test("a client that asks first may send its body", async (t) => {
    const server = await serve(t, echo);
    const socket = open(t, server.port);
    let answer = "";
    socket.on("data", (piece) => (answer += piece));
    socket.write(`POST / ${HEAD}Expect: 100-continue\r\nContent-Length: 2\r\n\r\n`);
    await until("the go-ahead", () => answer === "HTTP/1.1 100 Continue\r\n\r\n");
    socket.write("{}");
    await until("the answer", () => answer.endsWith('"size": 2, "body": "{}"}'));
  });

  test("each is one line on stderr", async (t) => {
    const server = await serve(t, echo);
    await server.ask("nonsense\r\n\r\n");
    await server.ask("CONNECT x:1 HTTP/1.1\r\n\r\n");
    await server.ask("GET / HTTP/2.0\r\n\r\n");
    assert.equal(server.said.length, 3, server.said.join("\n"));
    assert.match(server.said[0] ?? "", /^127\.0\.0\.1 - code 400, message bad request: /);
    assert.equal(server.said[1], "127.0.0.1 - code 501, message Unsupported method ('CONNECT')");
    assert.equal(server.said[2], '127.0.0.1 - "GET / HTTP/2.0" 505 -');
  });
});

describe("the end", () => {
  test("comes after the answers under way, and nobody new gets in", async (t) => {
    let count = 0;
    const { promise: isTime, resolve: answer } = Promise.withResolvers<void>();
    const slow: Handler = async (request) => {
      count += 1;
      await isTime;
      return reply(200, { size: (await request.body())?.length ?? null });
    };
    const server = await serve(t, slow, { endMs: 20_000 });
    const others = [open(t, server.port), open(t, server.port)];
    const closed = others.map((socket) => new Promise((resolve) => socket.on("end", resolve).resume()));
    others[1]?.write("GET / HT");
    const post = `POST /b ${HEAD}Content-Length: 2\r\n\r\n{}`;
    const under = [server.ask(`GET /a ${HEAD}\r\n`), server.ask(post)];
    await until("both are there", () => count === 2);
    let hasEnded = false;
    const end = server.end().then(() => (hasEnded = true));
    await Promise.all(closed);
    await assert.rejects(server.ask(`GET / ${HEAD}\r\n`), { code: "ECONNREFUSED" });
    assert.equal(hasEnded, false);
    const began = performance.now();
    answer();
    const answers = (await Promise.all(under)).map(({ status, body }) => `${status} ${body}`);
    assert.deepEqual(answers, ['200 {"size": 0}', '200 {"size": 2}']);
    await end;
    assert.ok(performance.now() - began < 10_000); // It waits for nothing else.
    await server.end(); // Once more does nothing.
  });

  test("comes after an answer that is still on its way", async (t) => {
    const text = `"${"x".repeat(20_000_000)}"`; // More than the system takes at once.
    const server = await serve(t, async () => ({ status: 200, headers: {}, text }), { endMs: 20_000 });
    const socket = open(t, server.port);
    let size = 0;
    const isOver = new Promise((resolve) => socket.on("close", resolve));
    const hasBegun = new Promise<void>((resolve) => socket.on("data", (piece: Buffer) => {
      size += piece.length;
      if (size === piece.length) resolve(void socket.pause());
    }));
    socket.on("end", () => socket.end()).write(`GET / ${HEAD}\r\n`);
    await hasBegun;
    const end = server.end();
    await until("nobody new gets in", () => server.ask(`GET / ${HEAD}\r\n`).then(() => false, () => true));
    socket.resume();
    await Promise.all([isOver, end]);
    assert.ok(size > text.length, `${size} of ${text.length}`); // With its head.
  });

  test("does not wait for a client that has its answer", async (t) => {
    const server = await serve(t, async () => refuse(401, "unauthorized"), { dropMs: 20_000, endMs: 20_000 });
    const socket = open(t, server.port);
    const answered = new Promise((resolve) => socket.on("end", resolve).resume());
    socket.write(`POST / ${HEAD}Content-Length: 10\r\n\r\n`);
    await answered;
    const began = performance.now();
    await server.end();
    assert.ok(performance.now() - began < 5000);
  });

  test("does not wait for ever", async (t) => {
    const never: Handler = () => new Promise(() => undefined);
    const server = await serve(t, never, { endMs: 300 });
    const stuck = server.ask(`GET / ${HEAD}\r\n`);
    await new Promise((resolve) => setTimeout(resolve, 100));
    const began = performance.now();
    await server.end();
    const took = performance.now() - began;
    assert.ok(took >= 250 && took < 3000, `${took}`);
    assert.equal((await stuck).all, "");
  });
});

test("SSE survives write backpressure until drain", async (t) => {
  let frames = 0;
  const server = await serve(t, async () => ({
    status: 200,
    headers: { "Content-Type": "text/event-stream; charset=utf-8" },
    text: null,
    stream: async (write) => {
      for (let n = 0; n < 3; n += 1) {
        if (!(await Promise.resolve(write(`event: status\ndata: ${JSON.stringify({ n })}\n\n`)))) return;
        frames = n + 1;
      }
    },
  }));
  const socket = open(t, server.port);
  let buffer = "";
  const sawLast = new Promise<void>((resolve, reject) => {
    socket.on("data", (piece: Buffer) => {
      buffer += piece.toString();
      if (buffer.includes('"n":2')) resolve();
    });
    socket.on("error", reject);
  });
  socket.write(`GET /stream ${HEAD}\r\n`);
  await until("response headers", () => buffer.includes("200 OK"), 3000);
  socket.pause();
  await new Promise((resolve) => setTimeout(resolve, 100));
  socket.resume();
  await sawLast;
  socket.end();
  assert.equal(frames, 3);
});

test("a port that is taken is named", async (t) => {
  const other = createServer();
  await new Promise<void>((resolve) => other.listen(0, "127.0.0.1", resolve));
  t.after(() => other.close());
  const { port } = other.address() as AddressInfo;
  await assert.rejects(listen(port, echo, () => undefined), {
    name: "StartError",
    message: `cannot listen on 127.0.0.1:${port}: Address already in use`,
  });
});
