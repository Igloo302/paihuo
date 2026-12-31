/** What an A2A client hears: cards, errors, and tasks that are there already. What becomes of a new one is in client-tasks.test.ts. */

import assert from "node:assert/strict";
import { mkdirSync, readFileSync, readdirSync, unlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import { taskIn } from "../src/ingress/a2a-task.ts";
import { LIMITS } from "../src/ingress/listen.ts";
import { installation } from "./core-help.ts";
import { joined, like } from "./help.ts";
import type { Parts, Short } from "./help.ts";
import { httpVectors } from "./http-help.ts";
import { request, routesOf, served, textOf } from "./route-help.ts";

interface ServerVectors {
  readonly limits: { readonly A2A_TEXT_MAX: number; readonly A2A_KEEP_ALIVE_SEC: number; readonly A2A_REASON_MAX: number };
  readonly acp: string;
  readonly cli: string;
  readonly registry: string;
  readonly logs: Readonly<Record<string, string | Parts>>;
  readonly cards: readonly { readonly path: string; readonly card: string; readonly etag: string }[];
  readonly addresses: readonly { readonly host: string | null; readonly proto: string | null; readonly url: string }[];
  /** Each character of a body is a byte. */
  readonly calls: readonly { readonly target: string; readonly body: string | Parts; readonly type: string; readonly version: string; readonly answer: Short }[];
}

const vectors = JSON.parse(readFileSync(join(import.meta.dirname, "a2a_server_vectors.json"), "utf8")) as ServerVectors;
const whole = (text: string | Parts): string => (typeof text === "string" ? text : joined(text));

/** paihuo in the folder of the vectors. */
async function known(t: TestContext) {
  const logs = Object.fromEntries(Object.entries(vectors.logs).map(([name, text]) => [`${name}.md`, whole(text)]));
  const { folder, clock, said, say, readRegistry } = installation(t, vectors.registry, logs);
  writeFileSync(join(folder, "acp-targets.json"), vectors.acp);
  writeFileSync(join(folder, "cli-targets.json"), vectors.cli);
  const core = await Core.prepare({ folder, home: "/nonexistent/home", keepDays: 0, clock, say });
  await core.begin();
  t.after(() => core.end());
  return { handler: routesOf(core, say), folder, said, readRegistry };
}

test("the answers are those of paihuo.py", async (t) => {
  const { handler, said, readRegistry } = await known(t);
  const before = readRegistry();
  for (const { target, body, type, version, answer } of vectors.calls) {
    const headers = { ...(type === "" ? {} : { "Content-Type": type }), ...(version === "" ? {} : { "A2A-Version": version }) };
    const reply = await handler(request("POST", `/a2a/${target}/`, { headers, body: Buffer.from(whole(body), "latin1") }));
    assert.deepEqual([reply.status, reply.headers], [200, {}]);
    assert.deepEqual(like(answer, await textOf(reply)), answer, `${String(body).slice(0, 300)} ${type} ${version}`);
  }
  assert.ok(vectors.calls.length > 600);
  assert.deepEqual([said, readRegistry()], [[], before]); // None of them has begun or ended anything.
});

test("a card is that of paihuo.py, with the address that the client has used", async (t) => {
  const { handler } = await known(t);
  for (const { path, card, etag } of vectors.cards) {
    for (const end of ["", ".well-known/agent-card.json", ".well-known/agent.json"]) {
      const reply = await handler(request("GET", `${path}${end}`, { headers: { Host: "x:1" }, key: null }));
      assert.deepEqual([reply.status, reply.text], [200, card], path);
      assert.deepEqual(reply.headers, { "Cache-Control": "private, max-age=60", ETag: etag });
    }
  }
  for (const { host, proto, url } of vectors.addresses) {
    const headers = { ...(host === null ? {} : { Host: host }), ...(proto === null ? {} : { "X-Forwarded-Proto": proto }) };
    const { text } = await handler(request("GET", "/a2a/acp:mock", { headers, key: null }));
    const card = JSON.parse(text ?? "") as { url: string; supportedInterfaces: { url: string }[] };
    assert.deepEqual([card.url, ...card.supportedInterfaces.map((one) => one.url)], [url, url, url], `${host} ${proto}`);
  }
});

test("/a2a has an address for each acp: and cli: target of this machine, and no other", async (t) => {
  const ask = await served(t);
  const unknown = [404, '{"error": "unknown A2A target: use /a2a/acp:<name>/ or /a2a/cli:<name>/"}'];
  for (const { path, card, call } of httpVectors.a2a.paths) {
    const target = path.replaceAll(" ", "%20");
    const got = await ask("GET", target, { key: null });
    if (card) assert.equal(got.status, 200, path);
    else if (/^\/(a2a|\.well-known)\//.test(path)) assert.deepEqual([got.status, got.text], unknown, path);
    else assert.equal(got.status, 401, path);
    if (!path.startsWith("/a2a/")) continue;
    const { status, text } = await ask("POST", target, { body: null });
    assert.deepEqual([status, text], call ? [413, httpVectors.too_large_for_a2a] : unknown, path);
  }
});

test("asking for a card or a target that is not there writes nothing", async (t) => {
  const { handler, folder } = await known(t);
  for (const name of ["acp-targets.json", "cli-targets.json"]) unlinkSync(join(folder, name));
  const before = readdirSync(folder);
  for (const target of ["acp:mock", "cli:plain"]) {
    for (const method of ["GET", "POST"]) assert.equal((await handler(request(method, `/a2a/${target}/`))).status, 404);
  }
  assert.deepEqual(readdirSync(folder), before);
});

test("the version may be in the address, and that in the head counts more", async (t) => {
  const { handler } = await known(t);
  const code = async (query: string, headers = {}): Promise<number | undefined> => {
    const body = '{"jsonrpc": "2.0", "id": 1, "method": "ListTasks"}';
    const answer = JSON.parse(await textOf(await handler(request("POST", `/a2a/acp:mock${query}`, { headers, body })))) as { error?: { code: number } };
    return answer.error?.code;
  };
  assert.deepEqual([await code("?A2A-Version=1.0"), await code("/?A2A-Version=7.0"), await code("?A2A-Version=&A2A-Version=7")], [undefined, -32009, -32009]);
  assert.deepEqual([await code("?A2A-Version=7", { "A2A-Version": "0.3" }), await code("?A2A-Version=7", { "A2A-Version": "" })], [undefined, -32009]);
});

test("an unexpected error is an answer too, and only stderr tells more", async (t) => {
  const { handler, said, folder } = await known(t);
  unlinkSync(join(folder, "logs/acp-4.md"));
  mkdirSync(join(folder, "logs/acp-4.md")); // Nobody can read that.
  const body = '{"jsonrpc": "2.0", "id": "x", "method": "GetTask", "params": {"id": "acp-4"}}';
  const answer = await textOf(await handler(request("POST", "/a2a/acp:mock", { body })));
  assert.equal(answer, '{"jsonrpc": "2.0", "id": "x", "error": {"code": -32603, "message": "Internal error"}}');
  assert.match(said.join("\n"), /acp-4\.md is not a file/);
});

test("of a text that nobody has read from its start, nobody says how much is missing", () => {
  const long = { text: `${"y".repeat(10)}${"\u{1f600}".repeat(100_000)}`, cut: true };
  const task = { id: "a", sid: "a", context: "c", state: "completed", changed: "x", result: "", said: long, note: null } as const;
  const words = (said: typeof long): string => {
    const { artifacts } = taskIn(false, { ...task, said }) as { artifacts: { parts: { text: string }[] }[] };
    return artifacts[0]?.parts[0]?.text ?? "";
  };
  const end = long.text.slice(10);
  assert.deepEqual([words(long), words({ ...long, cut: false })], ["more than ", ""].map((more) => `[paihuo: ${more}the first 10 characters were cut]\n${end}`));
  assert.equal(words({ text: end, cut: false }), end); // An emoji is one character.
});

test("the limits are those of the Python version", () => {
  assert.equal(LIMITS.aliveMs, vectors.limits.A2A_KEEP_ALIVE_SEC * 1000);
});
