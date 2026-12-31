import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import * as fs from "node:fs";
import { connect, createServer } from "node:net";
import type { AddressInfo } from "node:net";
import { dirname, join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { systemClock, within } from "../src/os/clock.ts";
import { VERSION } from "../src/version.ts";
import { Far, task } from "./a2a-help.ts";
import { shell, writeTargets } from "./cli-help.ts";
import { folder, until } from "./help.ts";
import { ask, freePort, run, served } from "./http-help.ts";
import type { Start } from "./http-help.ts";
import { Box, writeNodes } from "./node-help.ts";
import { ClaudeCode, Codex, ID, claudePath, codexPath } from "./transcript-help.ts";

const root = process.getuid?.() === 0;
const AT = "2020-01-01T00:00:00Z";
const FILES = "a2a-targets.json acp-targets.json api-key.txt cli-targets.json logs nodes.json paihuo.lock plugins.json registry.json".split(" ");
const ENTRY = { target: "cli:x", kind: "cli", at: AT, activity: "done", result: "fine", expired: true, settled: true };

function names(place: string): string[] {
  return fs.readdirSync(place).sort();
}

/** What a start that fails says, and that it ends with this code. */
async function refusal(t: TestContext, start: Start, code = 1): Promise<string> {
  const program = run(t, { ...start, env: { PAIHUO_PORT: String(await freePort()), ...start.env } });
  assert.equal(await program.over, code, program.said());
  const [line = "", ...more] = program.said().split("\n");
  assert.deepEqual(more, [""], program.said()); // One line is enough.
  return line;
}

describe("a start", () => {
  test("makes what is missing, says where it listens, and ends with 0", async (t) => {
    await Promise.all((["SIGTERM", "SIGHUP", "SIGINT"] as const).map(async (signal) => {
      const place = folder(t);
      const elsewhere = signal === "SIGINT"; // Named, and not the folder that it is called in.
      const server = await served(t, elsewhere ? { folder: place, args: [place], env: {} } : { folder: place });
      assert.equal(server.said(), `paihuo listening on http://127.0.0.1:${server.port}\n`);
      assert.equal((await server.ask("GET", "/sessions")).status, 200);
      assert.deepEqual(names(place), FILES);
      const modes = FILES.map((name) => fs.statSync(join(place, name)).mode & 0o777);
      assert.deepEqual(modes, FILES.map((name) => (name === "logs" ? 0o700 : 0o600)));
      server.kill(signal);
      assert.equal(await server.over, 0, server.said());
      assert.equal(server.said().split("\n").length, 3);
    }));
  });

  test("a second one in the same folder ends, and changes nothing, whichever version is there", async (t) => {
    const place = folder(t);
    for (const old of [false, true]) {
      const server = await served(t, { folder: place, old });
      const before = names(place).map((name) => [name, fs.statSync(join(place, name)).mtimeMs]);
      for (const start of [{ folder: place }, { folder: "/", args: [place] }]) {
        assert.equal(await refusal(t, start), `another paihuo is already running in ${place}`);
      }
      assert.deepEqual(names(place).map((name) => [name, fs.statSync(join(place, name)).mtimeMs]), before);
      if (!old) {
        const python = run(t, { folder: place, old: true, env: { PAIHUO_PORT: String(await freePort()) } });
        assert.equal(await python.over, 1);
        assert.match(python.said(), /^another paihuo is already running in /);
      }
      assert.equal((await server.ask("GET", "/targets")).status, 200);
      server.kill("SIGKILL");
      assert.equal(await server.over, "SIGKILL");
    }
    await served(t, { folder: place }); // The lock has gone with the process.
  });

  test("after kill -9 the key and the sessions are as they were", async (t) => {
    const place = folder(t);
    const runs = { ...ENTRY, activity: "processing", expired: false };
    fs.writeFileSync(join(place, "registry.json"), JSON.stringify({ sessions: { "cli-1": ENTRY, "cli-2": runs } }));
    const first = await served(t, { folder: place });
    assert.equal((await first.ask("POST", "/archive", '{"sid": "cli-1"}')).status, 200);
    const lists = (await first.ask("GET", "/sessions")).body;
    assert.match(lists, /FAIL paihuo restarted/);
    first.kill("SIGKILL");
    await first.over;
    const second = await served(t, { folder: place });
    assert.equal(second.key, first.key);
    assert.equal((await second.ask("GET", "/sessions")).body, lists);
  });

  test("removes sessions that are old enough", async (t) => {
    const place = folder(t);
    fs.writeFileSync(join(place, "registry.json"), JSON.stringify({ sessions: { "cli-1": ENTRY } }));
    const server = await served(t, { folder: place, env: { PAIHUO_KEEP_DAYS: "30" } });
    assert.match((await server.ask("GET", "/sessions")).body, /\{\\"sessions\\": \[\]\}/);
  });
});

test("the version is said without a folder, a port or a start", async (t) => {
  const place = folder(t);
  const program = run(t, { folder: place, args: ["--version"], env: { PAIHUO_PORT: "none", PAIHUO_FOLDERS: "~" } });
  assert.equal(await program.over, 0, program.said());
  // The command `paihuo` reads this line before it takes an archive.
  assert.equal(program.said(), `paihuo ${VERSION} (Node ${process.version}, ${process.platform}-${process.arch})\n`);
  assert.equal(program.complained(), "");
  assert.deepEqual(names(place), []);
});

test("in the place of a paihuo.py it takes the folder of that file, wherever it is called", async (t) => {
  const [place, elsewhere] = [folder(t), folder(t)];
  const server = await served(t, { folder: place, args: ["--instead-of", join(place, "paihuo.py")], env: {} });
  assert.equal((await server.ask("GET", "/sessions")).status, 200);
  const second = await refusal(t, { folder: elsewhere, args: ["--instead-of", join(place, "paihuo.py")] });
  assert.equal(second, `another paihuo is already running in ${place}`);
  assert.deepEqual([names(place), names(elsewhere)], [FILES, []]);
  server.kill("SIGTERM");
  assert.equal(await server.over, 0, server.said());
});

describe("a start that fails says why in one line", () => {
  test("wrong settings change nothing in the folder", async (t) => {
    const place = folder(t);
    for (const [env, line] of [
      [{ PAIHUO_PORT: "80.5" }, "PAIHUO_PORT must be a number from 1 to 65535, not '80.5'"],
      [{ PAIHUO_KEEP_DAYS: "-1" }, "PAIHUO_KEEP_DAYS must be a whole number of days from 0 to 999999999, not '-1'"],
      [{ PAIHUO_FOLDERS: "~" }, "PAIHUO_FOLDERS must list existing folders, each absolute or beginning with ~, not '~'"],
    ] as const) {
      assert.equal(await refusal(t, { folder: place, env }), line);
    }
    const wrong = [["--help"], ["-x"], [""], [place, "more"], ["--check-plugins", "x"], ["--version", place]];
    const python = join(place, "paihuo.py");
    const inPlace = [["--instead-of"], ["--instead-of", place], ["--instead-of", python, "more"], [`--instead-of=${python}`]];
    for (const args of [...wrong, ...inPlace]) {
      const line = await refusal(t, { folder: place, args }, 2);
      assert.match(line, /^usage: node main\.ts \[folder\], or node main\.ts --check-plugin <folder> .*, or node main\.ts --version$/, args.join(" "));
    }
    assert.deepEqual(names(place), []);
  });

  test("a folder, a key or a port that cannot be used", async (t) => {
    const place = folder(t);
    const nowhere = join(place, "none");
    const missing = `paihuo cannot start: [Errno 2] No such file or directory: '${nowhere}/paihuo.lock'`;
    assert.equal(await refusal(t, { folder: place, args: [nowhere] }), missing);
    fs.writeFileSync(join(place, "api-key.txt"), "");
    assert.equal(await refusal(t, { folder: place }), "api-key.txt is empty");
    fs.rmSync(join(place, "api-key.txt"));
    const other = createServer().listen(0, "127.0.0.1");
    t.after(() => other.close());
    await until("somebody else listens", () => other.listening);
    const { port } = other.address() as AddressInfo;
    fs.writeFileSync(join(place, "registry.json"), JSON.stringify({ sessions: { "cli-1": { kind: "cli" } } }));
    const line = await refusal(t, { folder: place, env: { PAIHUO_PORT: String(port) } });
    assert.equal(line, `cannot listen on 127.0.0.1:${port}: Address already in use`);
    // The sessions are not touched before the port is ours.
    assert.equal(fs.readFileSync(join(place, "registry.json"), "utf8"), '{"sessions":{"cli-1":{"kind":"cli"}}}');
  });

  test("a registry.json without the right to read it is left alone", { skip: root }, async (t) => {
    const place = folder(t);
    fs.writeFileSync(join(place, "registry.json"), "{}", { mode: 0o200 });
    const line = await refusal(t, { folder: place });
    assert.match(line, /^paihuo cannot start: \[Errno 13\] Permission denied: '.*registry\.json'$/);
    assert.equal(fs.statSync(join(place, "registry.json")).size, 2);
  });
});

test("whoever is in the middle of a request at the end still gets the answer, and it counts", async (t) => {
  const place = folder(t);
  fs.writeFileSync(join(place, "registry.json"), JSON.stringify({ sessions: { "cli-1": ENTRY } }));
  const server = await served(t, { folder: place });
  const socket = connect({ port: server.port, host: "127.0.0.1" });
  t.after(() => socket.destroy());
  let answer = "";
  socket.on("data", (piece) => (answer += piece)).on("error", () => undefined);
  const closed = new Promise((resolve) => socket.on("close", resolve));
  const body = '{"sid": "cli-1"}';
  const key = `Authorization: Bearer ${server.key}\r\n`;
  socket.write(`POST /archive HTTP/1.1\r\nHost: x\r\n${key}Content-Length: ${body.length}\r\n\r\n`);
  await new Promise((resolve) => setTimeout(resolve, 200));
  server.kill("SIGTERM");
  await new Promise((resolve) => setTimeout(resolve, 200));
  await assert.rejects(server.ask("GET", "/health")); // Nobody new gets in.
  socket.write(body);
  await closed;
  assert.match(answer, /^HTTP\/1\.1 200 OK\r\n[^]*\{"exit_code": 0, "stdout": "", "stderr": ""\}$/);
  assert.equal(await server.over, 0);
  assert.match(fs.readFileSync(join(place, "registry.json"), "utf8"), /"archived": true/);
});

test("whoever waits for the sessions when it ends is told so", async (t) => {
  const place = folder(t);
  const sessions = Object.fromEntries(Array.from({ length: 40_000 }, (_, n) => [`cli-${n}`, ENTRY]));
  fs.writeFileSync(join(place, "registry.json"), JSON.stringify({ sessions }));
  const port = await freePort();
  const program = run(t, { folder: place, env: { PAIHUO_PORT: String(port), PAIHUO_KEEP_DAYS: "30" } });
  const get = (path: string, key = ""): ReturnType<typeof ask> => ask(port, `GET ${path} HTTP/1.1\r\n${key}\r\n`);
  await until("the port is open", async () => (await get("/health").catch(() => null))?.status === 200);
  const key = fs.readFileSync(join(place, "api-key.txt"), "utf8").trim();
  const early = get("/sessions", `Authorization: Bearer ${key}\r\n`);
  assert.equal((await get("/health")).status, 200); // So the one before it has been read, too.
  program.kill("SIGTERM");
  const { status, body } = await early;
  assert.deepEqual([status, body], [503, '{"error": "paihuo is stopping"}']);
  assert.equal(await program.over, 0);
  assert.equal(program.said().split("\n").at(-2), '127.0.0.1 - "GET /sessions HTTP/1.1" 503 -');
  assert.doesNotMatch(program.said(), /Error|listening/);
});

test("the key of paihuo goes to no other machine, and a token to no agent", async (t) => {
  const place = folder(t);
  writeTargets(place, [shell("env", "env")]);
  const write = (name: string, rows: unknown): void => fs.writeFileSync(join(place, name), JSON.stringify(rows));
  fs.writeFileSync(join(place, "api-key.txt"), "the-key\n");
  const server = await served(t, { folder: place, env: { FAR_TOKEN: "t-1", COPY: " the-key " } });
  const post = async (path: string, body: object) => JSON.parse((await server.ask("POST", path, JSON.stringify(body))).body) as Record<string, unknown>;
  // Nobody asks for the address of this name: the key is looked at first.
  for (const source of [{ token_file: "api-key.txt" }, { token_env: "COPY" }]) {
    write("a2a-targets.json", [{ name: "far", url: "https://box.invalid/", ...source }]);
    const { error, stderr } = await post("/start", { target: "a2a:far", text: "x" });
    assert.deepEqual([error, stderr], ["a2a start failed", "the token is the key of this paihuo, which stays here"]);
  }
  const far = await Far.listening(t);
  far.script("SendMessage", task("completed", { outputs: ["RESULT: fine"] }));
  write("a2a-targets.json", [{ name: "far", url: far.url, token_env: "FAR_TOKEN" }]);
  const { sid } = await post("/start", { target: "a2a:far", text: "x" });
  assert.match((await server.ask("GET", `/wait?sid=${String(sid)}&timeout=20`)).body, /"activity": "waiting_for_input"/);
  assert.deepEqual(new Set(far.heard.map(({ headers }) => headers.authorization)), new Set(["Bearer t-1"]));
  const { sid: other } = await post("/start", { target: "cli:env", text: "x" });
  await server.ask("GET", `/wait?sid=${String(other)}&timeout=20`);
  const variables = fs.readFileSync(join(place, "logs", `${String(other)}.md`), "utf8");
  assert.ok(variables.includes("PATH=") && !variables.includes("t-1"));
  server.kill("SIGTERM");
  assert.equal(await server.over, 0);
});

test("names that nobody can look up keep no other node from being found, and paihuo from no end", async (t) => {
  const [place, box] = [folder(t), await Box.listening(t)];
  writeTargets(place, [shell("env", "env")]);
  const names = Array.from({ length: 8 }, (_, n) => `off-${n}`);
  assert.equal(spawnSync("mkfifo", names.map((name) => join(place, name))).status, 0);
  // As for the name of a machine that is off, each lookup keeps a thread of Node busy, for as long as nobody writes into the pipe.
  const hook = join(place, "hook.mjs");
  fs.writeFileSync(hook, `
    import { open } from "node:fs"; import dns from "node:dns/promises"; import { syncBuiltinESMExports } from "node:module";
    const { lookup } = dns;
    dns.lookup = (host, options) => host.startsWith("off-") ? new Promise((resolve) => open(host, "r", resolve)) : lookup(host, options);
    syncBuiltinESMExports();`);
  const server = await served(t, { folder: place, env: { LANG: "en_US.UTF-8" }, command: [process.execPath, "--import", hook, join(import.meta.dirname, "../src/main.ts")] });
  const { sid } = JSON.parse((await server.ask("POST", "/start", '{"target": "cli:env", "text": "x"}')).body) as { sid: string };
  await server.ask("GET", `/wait?sid=${sid}`);
  assert.doesNotMatch(fs.readFileSync(join(place, `logs/${sid}.md`), "utf8"), /UV_THREADPOOL_SIZE/); // That is only for paihuo itself.
  const token_file = "box.token";
  const off = names.map((name) => [name, { url: `https://${name}`, token_file }] as const);
  writeNodes(place, [...off, ["near", box], ["box", { url: box.url.replace("127.0.0.1", "localhost"), token_file: "near.token" }]]);
  fs.writeFileSync(join(place, token_file), "x");
  const { nodes } = JSON.parse((await server.ask("GET", "/targets")).body) as { nodes: object };
  const late = "node unreachable: cannot connect: timed out";
  assert.deepEqual(nodes, { ...Object.fromEntries(names.map((name) => [name, late])), near: "ok", box: "ok" });
  server.kill("SIGTERM");
  assert.equal(await within(systemClock, 10_000, server.over), 0);
});

test("200 who wait for a turn keep nobody else waiting, and at the end they are told so", async (t) => {
  const place = folder(t);
  // What an old version has left: it says that it runs, and nobody will ever say more.
  const stuck = { ...ENTRY, activity: "processing" };
  fs.writeFileSync(join(place, "registry.json"), JSON.stringify({ sessions: { "cli-1": ENTRY, "cli-2": stuck } }));
  const server = await served(t, { folder: place });
  const tool = '{"name": "wait", "arguments": {"sid": "cli-2", "timeout": 600}}';
  const call = `{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": ${tool}}`;
  const all: ReturnType<typeof server.ask>[] = [];
  for (let n = 0; n < 200; n += 1) {
    all.push(n % 2 === 0 ? server.ask("GET", "/wait?timeout=600&sid=cli-2") : server.ask("POST", "/mcp", call));
    // A Mac keeps only 128 of them in line, and resets the others.
    if (n % 50 === 49) assert.equal((await server.ask("GET", "/health")).status, 200);
  }
  const others = Array.from({ length: 50 }, () => server.ask("GET", "/wait?timeout=600&sid=cli-1"));
  for (const answer of await Promise.all(others)) assert.match(answer.body, /"timed_out": false/);
  server.kill("SIGTERM");
  const stopping = '{"error": "paihuo is stopping"}';
  // If paihuo waited for them, it would cut them off after a while, and they had no answer.
  for (const [n, { status, body }] of (await Promise.all(all)).entries()) {
    if (n % 2 === 0) assert.deepEqual([status, body], [503, stopping]);
    else assert.ok(body.includes(JSON.stringify(stopping)) && body.includes('"isError": true'), body);
  }
  assert.equal(await server.over, 0);
  assert.doesNotMatch(server.said(), /Error|Warning/);
});

test("whoever waits for a turn when paihuo ends is told how it has ended", async (t) => {
  const place = folder(t);
  writeTargets(place, [shell("hangs", "trap '' TERM; echo up; n=0; while [ $n -lt 300 ]; do sleep 0.1; n=$((n+1)); done")]);
  const server = await served(t, { folder: place });
  const { sid } = JSON.parse((await server.ask("POST", "/start", '{"target": "cli:hangs", "text": "x"}')).body) as { sid: string };
  const waits = [server.ask("GET", `/wait?timeout=600&sid=${sid}`), server.ask("GET", `/wait?timeout=600&sids=${sid}`)];
  await until("it runs", async () => (await server.ask("GET", `/show?sid=${sid}`)).body.includes("up"));
  server.kill("SIGTERM");
  // Its agent needs two seconds, for it does not listen. Nobody new gets in meanwhile.
  await new Promise((resolve) => setTimeout(resolve, 300));
  await assert.rejects(server.ask("GET", "/health"));
  const [one, several] = await Promise.all(waits);
  assert.match(one?.body ?? "", /"activity": "failed", "timed_out": false/);
  assert.match(several?.body ?? "", /"result": "FAIL paihuo stopped"/);
  assert.equal(await server.over, 0);
});

test("a question for millions of lines does not take all the memory", async (t) => {
  const place = folder(t);
  fs.writeFileSync(join(place, "registry.json"), JSON.stringify({ sessions: { "cli-1": ENTRY } }));
  fs.mkdirSync(join(place, "logs"));
  fs.writeFileSync(join(place, "logs/cli-1.md"), "\n".repeat(32_000_000));
  // Half of what Node takes by itself on a small computer. Python would need more.
  const server = await served(t, { folder: place, env: { NODE_OPTIONS: "--max-old-space-size=512" } });
  assert.equal((await server.ask("GET", "/show?sid=cli-1&limit=99999999")).status, 200);
});

test("a conversation of the user becomes a file, and stderr does not tell which one", async (t) => {
  const [place, home] = [folder(t), folder(t)];
  const target = { name: "x", cmd: "claude", extract: "last-line" };
  fs.writeFileSync(join(place, "cli-targets.json"), JSON.stringify([target, { ...target, name: "y", cmd: "codex" }]));
  const [claude, codex] = [new ClaudeCode(), new Codex()];
  claude.user("Hello from one");
  codex.turn("Hello from the other", "Hello yourself.");
  for (const [path, one] of [[claudePath(), claude], [codexPath(), codex]] as const) {
    const file = join(home, path.slice(1)); // Not in the usual folders.
    fs.mkdirSync(dirname(file), { recursive: true });
    fs.writeFileSync(file, one.text());
  }
  const env = { CLAUDE_CONFIG_DIR: join(home, "claude"), CODEX_HOME: join(home, "codex") };
  const server = await served(t, { folder: place, env });
  for (const [name, text] of [["x", "Hello from one"], ["y", "Hello from the other"]]) {
    const { status, body } = await server.ask("POST", "/transcript", JSON.stringify({ target: `cli:${name}`, native_id: ID }));
    assert.equal(status, 200, body);
    assert.equal(body.includes("Hello"), false);
    const { path } = JSON.parse(body) as { path: string };
    const { turns } = JSON.parse(fs.readFileSync(path, "utf8")) as { turns: { text: string }[] };
    assert.deepEqual([dirname(path), turns[0]?.text], [join(place, "handoffs"), text]);
  }
  assert.deepEqual([server.said().includes(ID), server.said().includes("Hello")], [false, false]);
});

test("paihuo goes on when nobody reads what it says", async (t) => {
  const server = await served(t, { folder: folder(t) });
  server.deafen();
  for (let turn = 0; turn < 5; turn += 1) assert.equal((await server.ask("GET", "/sessions")).status, 200);
  server.kill("SIGTERM");
  assert.equal(await server.over, 0);
});

test("the key is not on stderr, not even if somebody puts it into an address", async (t) => {
  const place = folder(t);
  fs.writeFileSync(join(place, "api-key.txt"), "ab+cd/ef=="); // One that somebody has chosen.
  const server = await served(t, { folder: place });
  const answer = await server.ask("GET", `/${server.key}?key=${encodeURIComponent(server.key)}`);
  assert.deepEqual([answer.status, answer.all.includes(server.key)], [404, false]);
  await until("its line is there", () => server.said().includes("404"));
  assert.ok(server.said().includes('127.0.0.1 - "GET /[key]?key=[key] HTTP/1.1" 404 -\n'), server.said());
});
