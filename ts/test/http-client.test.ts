import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import * as fs from "node:fs";
import * as http from "node:http";
import * as net from "node:net";
import type { AddressInfo } from "node:net";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";
import * as tls from "node:tls";

import { CONNECT_MS, HttpError, ask } from "../src/os/http-client.ts";
import type { Question } from "../src/os/http-client.ts";
import { NODE_NEEDS, oncePerName } from "../src/os/names.ts";
import { originOf } from "../src/os/url.ts";
import { PYTHON, folder, helper, until, vectors } from "./help.ts";
import { freePort } from "./http-help.ts";

const ROOT = join(import.meta.dirname, "../..");
const HALF = "HTTP/1.1 200 OK\r\nContent-Length: 500\r\n\r\nab";
const MODULE = JSON.stringify(join(import.meta.dirname, "../src/os/http-client.ts"));

/** Listens on a free port until the test is over, and then ends all connections. */
async function listen(t: TestContext, server: net.Server, host = "127.0.0.1", port = 0): Promise<number> {
  const open = new Set<net.Socket>();
  server.on("connection", (socket: net.Socket) => {
    open.add(socket);
    socket.on("error", () => undefined).on("close", () => open.delete(socket));
  });
  await new Promise<void>((resolve, reject) => server.once("error", reject).listen(port, host, resolve));
  t.after(() => {
    server.close();
    for (const socket of open) socket.destroy();
  });
  return (server.address() as AddressInfo).port;
}

/** A server that says `script` to whoever has sent a whole head. */
function says(script: (socket: net.Socket) => void): net.Server {
  return net.createServer((socket) => {
    let head = "";
    const read = (piece: Buffer): void => {
      head += piece.toString("latin1");
      if (!head.includes("\r\n\r\n")) return;
      socket.off("data", read);
      script(socket);
    };
    socket.on("data", read);
  });
}

function question(port: number, more: Partial<Question> = {}): Question {
  const base = { to: new URL(`http://127.0.0.1:${port}`), method: "GET", path: "/", limitMs: 10_000, most: 1000 } as const;
  return { ...base, ...more };
}

/** The error of a request that has to fail, as "why, reached: message". */
async function failure(asked: Promise<unknown>): Promise<string> {
  try {
    await asked;
  } catch (error) {
    assert.ok(error instanceof HttpError, String(error));
    return `${error.why}, ${error.reached}: ${error.message}`;
  }
  assert.fail("it did not fail");
}

describe("an answer", () => {
  test("what goes out and what comes back", async (t) => {
    const seen: unknown[] = [];
    let connections = 0;
    const server = http.createServer((request, response) => {
      const pieces: Buffer[] = [];
      request.on("data", (piece: Buffer) => pieces.push(piece));
      request.on("end", () => {
        seen.push([request.method, request.url, request.rawHeaders, Buffer.concat(pieces).toString()]);
        response.writeHead(202, { "Content-Type": "application/json" }).end('{"a": "活"}');
      });
    });
    const port = await listen(t, server.on("connection", () => (connections += 1)));
    const body = Buffer.from('{"text": "派"}');
    const headers = { Authorization: "Bearer k", "Content-Type": "application/json" };
    const post = question(port, { method: "POST", path: "/start?a=%20&b=//x", headers, body });
    const answer = await ask(post);
    assert.deepEqual([answer.status, answer.body.toString()], [202, '{"a": "活"}']);
    await ask(question(port));
    await ask(question(port, { method: "POST" }));
    const own = ["Authorization", "Bearer k", "Content-Type", "application/json"];
    const always = ["Host", `127.0.0.1:${port}`, "Accept-Encoding", "identity", "Connection", "close"];
    assert.deepEqual(seen, [
      ["POST", "/start?a=%20&b=//x", [...own, ...always, "Content-Length", "15"], '{"text": "派"}'],
      ["GET", "/", always, ""],
      ["POST", "/", [...always, "Content-Length", "0"], ""],
    ]);
    assert.equal(connections, 3);
  });

  test("a redirect and an error of the other side are answers too", async (t) => {
    let asked = 0;
    const server = http.createServer((request, response) => {
      asked += 1;
      const status = Number(request.url?.slice(1));
      response.writeHead(status, status === 302 ? { Location: "/200" } : {}).end(String(status));
    });
    const port = await listen(t, server);
    for (const status of [302, 401, 404, 500, 204]) {
      const answer = await ask(question(port, { path: `/${status}` }));
      assert.deepEqual([answer.status, answer.body.toString()], [status, status === 204 ? "" : String(status)]);
    }
    assert.equal(asked, 5);
  });

  test("without a length, in chunks, and after a 100", async (t) => {
    for (const text of [
      "HTTP/1.0 200 OK\r\n\r\nhello",
      "HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nhel\r\n2;x=y\r\nlo\r\n0\r\n\r\n",
      "HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhello and more",
    ]) {
      const port = await listen(t, says((socket) => socket.end(text)));
      assert.equal((await ask(question(port))).body.toString(), "hello", text);
    }
  });

  test("what is not quite HTTP, but means only one thing", async (t) => {
    const broken = "lost, perhaps: no answer: broken HTTP";
    for (const [text, expected] of [
      ["HTTP/1.1 200 OK\nContent-Length: 2\n\nok", "ok"],
      ["HTTP/1.1 200 OK\r\nX: a\r\n b\r\nContent-Length: 2\r\n\r\nok", "ok"],
      ["HTTP/1.1 200 OK\r\nX: a\x01b\r\nContent-Length: 2\r\n\r\nok", "ok"],
      ["HTTP/1.2 200 OK\r\nContent-Length: 2\r\n\r\nok", "ok"],
      ["HTTP/1.1 200 OK\r\nContent-Length: 9\r\nTransfer-Encoding: chunked\r\n\r\n2\r\nok\r\n0\r\n\r\n", "ok"],
      // These paihuo.py reads too, but Node does not.
      ["HTTP/1.1 200 OK\r\nX : a\r\nContent-Length: 2\r\n\r\nok", broken],
      ["HTTP/1.1 200 OK\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\nok", broken],
    ] as const) {
      const port = await listen(t, says((socket) => socket.end(text)));
      const said = ask(question(port)).then((answer) => answer.body.toString());
      assert.equal(expected === broken ? await failure(said) : await said, expected, JSON.stringify(text));
    }
  });

  test("an IPv6 address", async (t) => {
    let host = "";
    const server = http.createServer((request, response) => {
      host = request.headers.host ?? "";
      response.end("six");
    });
    let port: number;
    try {
      port = await listen(t, server, "::1");
    } catch {
      return t.skip("no IPv6 here");
    }
    const answer = await ask(question(0, { to: new URL(`http://[::1]:${port}/ignored`) }));
    assert.deepEqual([answer.body.toString(), host], ["six", `[::1]:${port}`]);
  });

  test("a large body in both directions", async (t) => {
    const body = Buffer.alloc(5_000_000, "abc");
    const port = await listen(t, http.createServer((request, response) => void request.pipe(response)));
    const answer = await ask(question(port, { method: "POST", body, most: body.length }));
    assert.ok(answer.body.equals(body));
  });

  test("a request that would break the protocol does not go out", async (t) => {
    let connections = 0;
    const port = await listen(t, net.createServer(() => (connections += 1)));
    for (const more of [
      { path: "/a b" },
      { path: "/a\r\nX: y" },
      { path: "http://elsewhere/" },
      { path: "" },
      { headers: { "X-A": "a\r\nX-B: b" } },
      { headers: { "X A": "a" } },
      { to: new URL("ftp://127.0.0.1/") },
    ]) {
      await assert.rejects(ask(question(port, more)), TypeError, JSON.stringify(more));
    }
    assert.equal(connections, 0);
  });
});

describe("limits", () => {
  test("the time is for the whole exchange, not for each piece", async (t) => {
    const drip = (first: string) => (socket: net.Socket) => {
      socket.write(first);
      const timer = setInterval(() => socket.write("x"), 50);
      socket.on("close", () => clearInterval(timer));
    };
    for (const [first, reached] of [
      ["HTTP/1.1 200 ", "perhaps"],
      ["HTTP/1.1 200 OK\r\nX-Slow: ", "perhaps"],
      ["HTTP/1.1 200 OK\r\n\r\n", "yes"],
      ["HTTP/1.1 200 OK\r\nContent-Length: 900\r\n\r\n", "yes"],
    ] as const) {
      const port = await listen(t, says(drip(first)));
      const began = performance.now();
      assert.equal(await failure(ask(question(port, { limitMs: 500 }))), `late, ${reached}: no answer: timed out`);
      const took = performance.now() - began;
      assert.ok(took >= 490 && took < 5000, `${took} ms`);
    }
  });

  test("a connection has as long as in paihuo.py", () => {
    assert.equal(CONNECT_MS, vectors.limits.REMOTE_CONNECT_SEC * 1000);
  });

  test("what the connection has taken is not given again to the answer", async (t) => {
    const port = await listen(t, says(() => undefined));
    const lookup = async () => {
      await new Promise((resolve) => setTimeout(resolve, 1500));
      return [{ address: "127.0.0.1" }];
    };
    const began = performance.now();
    const asked = ask(question(port, { limitMs: 2000 }), { lookup });
    assert.equal(await failure(asked), "late, perhaps: no answer: timed out");
    const took = performance.now() - began;
    assert.ok(took >= 1980 && took < 3400, `${took} ms`);
  });

  test("the size of the answer", async (t) => {
    let closed = 0;
    const endless = (head: string) => (socket: net.Socket) => {
      socket.on("close", () => (closed += 1));
      const more = (): void => {
        if (socket.destroyed) return;
        if (socket.write(`3e8\r\n${"x".repeat(1000)}\r\n`)) setImmediate(more);
        else socket.once("drain", more);
      };
      socket.write(`HTTP/1.1 200 OK\r\n${head}\r\n\r\n`);
      more();
    };
    for (const head of ["Transfer-Encoding: chunked", "Content-Length: 99999999999", "X: y"]) {
      const port = await listen(t, says(endless(head)));
      assert.equal(await failure(ask(question(port))), "too large, yes: the answer is larger than 1000 bytes");
    }
    await until("the other side has no connection left", () => closed === 3);
    const port = await listen(t, http.createServer((_, response) => response.end("x".repeat(1000))));
    assert.equal((await ask(question(port))).body.length, 1000);
    assert.equal(await failure(ask(question(port, { most: 999 }))), "too large, yes: the answer is larger than 999 bytes");
  });

  test("a body in very small pieces takes no more memory than it is large", async (t) => {
    const most = 3_000_000;
    const pieces = "1\r\nx\r\n".repeat(10_000);
    const port = await listen(t, says((socket) => {
      let left = most / 10_000;
      const more = (): void => {
        while (left > 0 && !socket.destroyed) {
          left -= 1;
          if (!socket.write(pieces)) return void socket.once("drain", more);
        }
        socket.end("0\r\n\r\n");
      };
      socket.write("HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n");
      more();
    }));
    // An object for each piece would take more than 500 MB. This process may have 150.
    const script = `
      import { ask } from ${MODULE};
      const to = new URL("http://127.0.0.1:${port}");
      const answer = await ask({ to, method: "GET", path: "/", limitMs: 60000, most: ${most} });
      console.log(answer.body.length);`;
    const args = ["--max-old-space-size=150", "--input-type=module", "-e", script];
    assert.equal(await helper(t, process.execPath, args).line(), String(most));
  });

  test("the size of the headers", async (t) => {
    const long = (size: number) => (socket: net.Socket) =>
      void socket.end(`HTTP/1.1 200 OK\r\nX: ${"x".repeat(size)}\r\n\r\nok`);
    const port = await listen(t, says(long(100_000)));
    assert.equal(await failure(ask(question(port))), "lost, perhaps: no answer: broken HTTP");
    assert.equal((await ask(question(await listen(t, says(long(50_000)))))).body.toString(), "ok");
  });

  test("no time at all", async (t) => {
    let connections = 0;
    const port = await listen(t, net.createServer(() => (connections += 1)));
    assert.equal(await failure(ask(question(port, { limitMs: 0 }))), "unreachable, no: cannot connect: timed out");
    assert.equal(connections, 0);
  });
});

describe("whether the other side may have got it", () => {
  /** The same request from paihuo.py: "how: message". */
  const REMOTE = `
import importlib.util, os, sys, time
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location("paihuo_copy", os.path.join(sys.argv[1], "paihuo.py"))
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
try:
    conn = mod.remote_connect(sys.argv[2], 1)
    print(mod.remote_exchange(conn, time.monotonic() + 1, 1000, "GET", "/", None, {}))
except mod.RemoteError as exc:
    print("%s: %s" % (exc.how, exc))
`;

  test("in the same cases and with the same words as paihuo.py", async (t) => {
    const place = folder(t);
    for (const name of ["paihuo.py", "history_stats.py"] as const) {
      fs.copyFileSync(join(ROOT, name), join(place, name));
    }
    const cases: (readonly [string, number])[] = [["refused", await freePort()]];
    for (const [name, script] of [
      ["silent", () => undefined],
      ["hangs up", (socket: net.Socket) => void socket.end()],
      ["no HTTP", (socket: net.Socket) => void socket.end("SSH-2.0-x\r\n\r\n")],
      ["cut off", (socket: net.Socket) => void socket.end(HALF)],
      ["silent in the middle", (socket: net.Socket) => void socket.write(HALF)],
      ["too large", (socket: net.Socket) => void socket.end(`HTTP/1.1 200 OK\r\n\r\n${"x".repeat(2000)}`)],
    ] as const) {
      cases.push([name, await listen(t, says(script))]);
    }
    const hows: Readonly<Record<string, string>> = {
      unreachable: "refused",
      late: "late",
      lost: "lost",
      "too large": "",
    };
    const found: (readonly [string, string, string])[] = [];
    for (const [name, port] of cases) {
      const other = await helper(t, PYTHON, ["-c", REMOTE, place, `http://127.0.0.1:${port}`]).line();
      const asked = ask(question(port, { limitMs: 1000 }));
      const error = await asked.then(() => assert.fail(name), (error: unknown) => error as HttpError);
      assert.equal(`${hows[error.why]}: ${error.message}`, other, name);
      found.push([name, error.why, error.reached]);
    }
    assert.deepEqual(found, [
      ["refused", "unreachable", "no"],
      ["silent", "late", "perhaps"],
      ["hangs up", "lost", "perhaps"],
      ["no HTTP", "lost", "perhaps"],
      ["cut off", "lost", "yes"],
      ["silent in the middle", "late", "yes"],
      ["too large", "too large", "yes"],
    ]);
  });

  test("a name that nobody knows", async () => {
    const error = Object.assign(new Error("getaddrinfo ENOTFOUND x"), { code: "ENOTFOUND", errno: -3008 });
    const words = /^unreachable, no: cannot connect: (nodename nor servname|Name or service not known)/;
    assert.match(await failure(ask(question(80), { lookup: () => Promise.reject(error) })), words);
    const slow = (): Promise<never> => new Promise(() => undefined);
    assert.equal(await failure(ask(question(80, { limitMs: 200 }), { lookup: slow })), "unreachable, no: cannot connect: timed out");
  });
});

describe("names", () => {
  test("a host that no name can be is one that nobody finds", async () => {
    const looked: string[] = [];
    const lookup = (host: string): Promise<never> => {
      looked.push(host);
      return Promise.reject(Object.assign(new Error("getaddrinfo ENOTFOUND"), { code: "ENOTFOUND", errno: -3008 }));
    };
    const hosts = ["a%zz", "1.2.3.4.5", "a|b", "x_y", "127.1"]; // new URL() refuses some of them, and changes the last one.
    for (const host of hosts) {
      const asked = ask(question(0, { to: originOf(`http://${host}/`) }), { lookup });
      assert.match(await failure(asked), /^unreachable, no: cannot connect: (nodename nor|Name or service)/, host);
    }
    assert.deepEqual(looked, hosts);
  });

  test("a name is looked up once, however many ask for it at the same time", async () => {
    const looked: string[] = [];
    let answer = (_: readonly { readonly address: string }[]): void => undefined;
    const lookup = oncePerName((host) => {
      looked.push(host);
      if (host === "unknown") return Promise.reject(new Error("unknown"));
      return new Promise((resolve) => (answer = resolve));
    });
    const both = [lookup("off"), lookup("off")];
    await assert.rejects(lookup("unknown"), { message: "unknown" });
    await assert.rejects(lookup("unknown"), { message: "unknown" }); // An answer is not kept.
    answer([{ address: "127.0.0.1" }]);
    assert.deepEqual(await Promise.all(both), [[{ address: "127.0.0.1" }], [{ address: "127.0.0.1" }]]);
    void lookup("off");
    assert.deepEqual(looked, ["off", "unknown", "unknown", "off"]);
  });

  test("a machine is found by its name while others are looked up in vain", async (t) => {
    const place = folder(t);
    const port = await listen(t, http.createServer((_, response) => response.end("found")));
    // Like the lookup of a name that nobody answers, opening such a pipe keeps a thread of Node busy.
    const pipes = Array.from({ length: 8 }, (_, n) => join(place, `${n}`));
    assert.equal(spawnSync("mkfifo", pipes).status, 0);
    const script = `
      import { open } from "node:fs";
      import { ask } from ${MODULE};
      for (const pipe of process.argv.slice(1)) open(pipe, "r", () => undefined);
      const to = new URL("http://localhost:${port}");
      const asked = ask({ to, method: "GET", path: "/", limitMs: 3000, most: 99 });
      console.log(await asked.then((answer) => answer.body.toString(), (error) => error.message));`;
    const { UV_THREADPOOL_SIZE: _, ...env } = process.env;
    const answer = (more: object): Promise<string> =>
      helper(t, process.execPath, ["--input-type=module", "-e", script, ...pipes], { ...env, ...more }).line();
    assert.equal(await answer(NODE_NEEDS), "found");
    assert.equal(await answer({}), "cannot connect: timed out"); // Else nobody needs it any more.
  });
});

describe("a signal ends it at any moment", () => {
  test("before the connection, while it waits, in the middle of the answer", async (t) => {
    let closed = 0;
    const count = (socket: net.Socket): void => void socket.on("close", () => (closed += 1));
    const silent = await listen(t, says(count));
    const middle = await listen(t, says((socket) => {
      count(socket);
      socket.write(HALF);
    }));
    const stopped = async (asked: Partial<Question>, port: number, by = {}): Promise<string> => {
      const stop = new AbortController();
      setTimeout(() => stop.abort(), 200);
      return failure(ask(question(port, { ...asked, signal: stop.signal }), by));
    };
    assert.equal(await failure(ask(question(silent, { signal: AbortSignal.abort() }))), "stopped, no: stopped");
    assert.equal(await stopped({}, silent, { lookup: () => new Promise(() => undefined) }), "stopped, no: stopped");
    assert.equal(await stopped({}, silent), "stopped, perhaps: stopped");
    assert.equal(await stopped({}, middle), "stopped, yes: stopped");
    await until("the connections are closed", () => closed === 2);
  });

  test("after the answer it does nothing", async (t) => {
    const port = await listen(t, http.createServer((_, response) => response.end("ok")));
    const stop = new AbortController();
    const answer = await ask(question(port, { signal: stop.signal }));
    stop.abort();
    assert.equal(answer.body.toString(), "ok");
  });
});

// A server whose queue is full: a new connection is made only when it begins to serve, as over a long way.
const FULL = `
import socket, sys, threading
server = socket.socket()
server.bind(("127.0.0.1", 0))
server.listen(1)
held = []
for _ in range(12):
    other = socket.socket()
    other.setblocking(False)
    try: other.connect(server.getsockname())
    except BlockingIOError: pass
    held.append(other)
print(server.getsockname()[1], flush=True)
sys.stdin.readline()
def answer(conn):
    try:
        if conn.recv(4096): conn.sendall(b"HTTP/1.1 200 OK\\r\\nContent-Length: 4\\r\\n\\r\\nslow")
    except OSError: pass
    conn.close()
while True:
    threading.Thread(target=answer, args=(server.accept()[0],), daemon=True).start()
`;

describe("a name with several addresses", () => {
  const both = () => Promise.resolve([{ address: "127.0.0.1" }, { address: "::1" }]);

  test("a far machine gets more than a moment", async (t) => {
    const slow = helper(t, PYTHON, ["-c", FULL]);
    const port = Number(await slow.line());
    setTimeout(() => slow.say("serve"), 700);
    const began = performance.now();
    const answer = await ask(question(port, { limitMs: 20_000 }), { lookup: both });
    assert.equal(answer.body.toString(), "slow");
    assert.ok(performance.now() - began > 500); // Node by itself gives up after 250 ms.
  });

  test("one that is silent leaves time for the next, and all together have one limit", async (t) => {
    const silent = helper(t, PYTHON, ["-c", FULL]);
    const port = Number(await silent.line());
    const began = performance.now();
    const lookup = () => Promise.resolve(Array.from({ length: 5 }, () => ({ address: "127.0.0.1" })));
    const late = "unreachable, no: cannot connect: timed out";
    assert.equal(await failure(ask(question(port, { connectMs: 1000 }), { lookup })), late);
    const took = performance.now() - began;
    assert.ok(took >= 980 && took < 4500, `${took} ms`); // All of it for each would be 5 s.
    try {
      await listen(t, http.createServer((_, response) => response.end("second")), "::1", port);
    } catch {
      return t.skip("no IPv6 here");
    }
    const answer = await ask(question(port, { connectMs: 800 }), { lookup: both });
    assert.equal(answer.body.toString(), "second");
  });
});

const OPENSSL_CONFIG = `
[req]
distinguished_name = name
x509_extensions = extensions
prompt = no
[name]
CN = localhost
[extensions]
subjectAltName = DNS:localhost
basicConstraints = critical, CA:TRUE
`;
const openssl = spawnSync("openssl", ["version"]).status === 0;

describe("TLS", { skip: !openssl && "needs openssl to make a certificate" }, () => {
  /** A server with a certificate for localhost, new in each run, which nobody trusts. */
  async function secure(t: TestContext) {
    const place = folder(t);
    const [config, key, cert] = ["config", "key", "cert"].map((name) => join(place, name)) as [string, string, string];
    fs.writeFileSync(config, OPENSSL_CONFIG);
    const args = ["req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2"];
    args.push("-config", config, "-keyout", key, "-out", cert);
    const made = spawnSync("openssl", args, { encoding: "utf8", timeout: 60_000 });
    assert.equal(made.status, 0, made.stderr);
    let requests = 0;
    const server = tls.createServer({ key: fs.readFileSync(key), cert: fs.readFileSync(cert) }, (socket) => {
      socket.on("error", () => undefined).once("data", () => {
        requests += 1;
        socket.end("HTTP/1.1 200 OK\r\nContent-Length: 6\r\n\r\nsecret");
      });
    });
    const port = await listen(t, server);
    const url = (host: string) => ({ to: new URL(`https://${host}:${port}`) });
    return { place, cert, url, requests: () => requests };
  }

  /** The variable counts only in this test: the others of this file run before or after it. */
  function trust(t: TestContext, file: string): void {
    process.env["SSL_CERT_FILE"] = file;
    t.after(() => delete process.env["SSL_CERT_FILE"]);
  }

  test("a certificate that nobody knows is refused, and nothing goes out", async (t) => {
    const { url, requests } = await secure(t);
    // Not with what Node says to those who write programs: nobody starts paihuo with an option for it.
    assert.match(await failure(ask(question(0, url("localhost")))), /^unreachable, no: cannot connect: [a-z -]*certificate$/);
    assert.equal(requests(), 0);
    // This variable switches the check off for a whole program, but not here.
    const script = `
      import { ask } from ${MODULE};
      const to = new URL(process.argv[1]);
      ask({ to, method: "GET", path: "/", limitMs: 9000, most: 99 }).then((a) => console.log(a.status), (e) => console.log(e.message));`;
    const env = { ...process.env, NODE_TLS_REJECT_UNAUTHORIZED: "0", NODE_NO_WARNINGS: "1" };
    const other = helper(t, process.execPath, ["--input-type=module", "-e", script, url("localhost").to.href], env);
    assert.match(await other.line(), /certificate/);
    assert.equal(requests(), 0);
  });

  test("SSL_CERT_FILE says whom to trust, but only for the right name", async (t) => {
    const { cert, url, requests } = await secure(t);
    trust(t, cert);
    assert.equal((await ask(question(0, url("localhost")))).body.toString(), "secret");
    assert.equal(requests(), 1);
    const wrong = "unreachable, no: cannot connect: the certificate is not valid for this name";
    assert.equal(await failure(ask(question(0, url("127.0.0.1")))), wrong);
    assert.equal(requests(), 1);
  });

  test("a list that is not there trusts nobody", async (t) => {
    const { place, url } = await secure(t);
    trust(t, join(place, "missing"));
    const missing = "unreachable, no: cannot connect: SSL_CERT_FILE cannot be read: No such file or directory";
    assert.equal(await failure(ask(question(0, url("localhost")))), missing);
    process.env["SSL_CERT_FILE"] = join(place, "config"); // No certificate in it.
    assert.match(await failure(ask(question(0, url("localhost")))), /^unreachable, no: .*certificate/);
  });

  test("a server that does not speak TLS, or does not answer", async (t) => {
    const plain = await listen(t, http.createServer((_, response) => response.end("x")));
    const silent = await listen(t, net.createServer());
    const hangsUp = await listen(t, net.createServer((socket) => void socket.once("data", () => socket.end())));
    const to = (port: number) => ({ to: new URL(`https://localhost:${port}`), limitMs: 1000 });
    assert.match(await failure(ask(question(0, to(plain)))), /^unreachable, no: cannot connect: [ -~]{5,60}$/);
    assert.equal(await failure(ask(question(0, to(silent)))), "unreachable, no: cannot connect: timed out");
    assert.match(await failure(ask(question(0, to(hangsUp)))), /^unreachable, no: cannot connect: [ -~]{5,90}$/);
  });
});

test("no proxy of the environment is used", async (t) => {
  let proxied = 0;
  const proxy = await listen(t, net.createServer(() => (proxied += 1)));
  const port = await listen(t, http.createServer((_, response) => response.end("direct")));
  const script = `
    import { ask } from ${MODULE};
    const answer = await ask({ to: new URL("http://127.0.0.1:${port}"), method: "GET", path: "/", limitMs: 9000, most: 99 });
    console.log(answer.body.toString());`;
  const address = `http://127.0.0.1:${proxy}`;
  const names = ["http_proxy", "HTTP_PROXY", "https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY"];
  const proxies = Object.fromEntries(names.map((name) => [name, address]));
  const env = { ...process.env, ...proxies, NODE_USE_ENV_PROXY: "1", NO_PROXY: "", no_proxy: "" };
  assert.equal(await helper(t, process.execPath, ["--input-type=module", "-e", script], env).line(), "direct");
  assert.equal(proxied, 0);
});
