/**
 * paihuo.py and the new version side by side: two copies of one folder, the same bytes to both.
 *
 * Where they differ, the new one is wrong, unless DIFFERENT says why it is not.
 */

import assert from "node:assert/strict";
import { join } from "node:path";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { until } from "./help.ts";
import { ask, served } from "./http-help.ts";
import type { Raw, Server } from "./http-help.ts";
import { copyOf, leftIn, livedIn, runsIn, sidsIn } from "./side-help.ts";
import { questions } from "./side-requests.ts";
import type { Question } from "./side-requests.ts";

/** Another version of Node may be less strict. Then the answers have to be the same. */
const NO_HTTP = "no client writes that, and the parser of Node is strict";
const NO_LENGTH = "refused in both; Python takes the body for an empty one";
const TWO_WAYS = "it can be read in two ways, and a proxy may take the other one";
const CUT_OFF = "a request without its end is not carried out";
const NOT_ASCII = "Python reads it as UTF-8, but the parser of Node takes no such address";
const SPACES = "the spaces around a value are no part of it, says RFC 9110";
const CODINGS = "Python looks only at how the first of these headers ends";
/** [status of Python, status here, why]. A status of 0 stands for no answer. */
const DIFFERENT: Readonly<Record<string, readonly [number, number, string]>> = {
  "GET http://x#/health": [404, 400, NO_HTTP],
  "HTTP/0.9": [0, 400, "nobody speaks it any more, so the line is cut off; Python answers without a head"],
  "HTTP/1.2": [200, 400, "there is no such version"],
  RTSP: [400, 200, "the parser of Node takes it for HTTP, and nobody sends it by mistake"],
  "an end of a line first": [0, 200, "RFC 9112 asks servers to skip it; Python closes the connection"],
  "line feeds only": [200, 400, NO_HTTP],
  tabs: [200, 400, NO_HTTP],
  "a path without a slash": [404, 400, NO_HTTP],
  "a path that is a query": [404, 400, NO_HTTP],
  "a control character in the path": [404, 400, NO_HTTP],
  "a path that is not ASCII": [404, 400, NOT_ASCII],
  "a query that is not ASCII": [200, 400, NOT_ASCII],
  "a control character in the query": [200, 400, NO_HTTP],
  "another scheme and a semicolon": [404, 200, "in Python a semicolon means something else after schemes that it does not know"],
  "a scheme without a host": [200, 400, NO_HTTP],
  "a host that nobody can read": [500, 200, "nobody needs the host; in Python it is an unexpected error"],
  "a header without a colon": [401, 400, NO_HTTP],
  "a header without a name": [200, 400, NO_HTTP],
  "a space before the colon": [401, 400, NO_HTTP],
  "a header on two lines": [401, 400, NO_HTTP],
  "a zero byte in a header": [200, 400, NO_HTTP],
  "a space after an origin": [403, 405, SPACES],
  "a space after a length": [400, 404, SPACES],
  "a length that is no number": [400, 400, NO_LENGTH],
  "a length below 0": [400, 400, NO_LENGTH],
  "a length with a sign": [400, 400, NO_LENGTH],
  "two lengths": [404, 400, TWO_WAYS],
  "chunks and a length": [404, 400, TWO_WAYS],
  "identity and a length": [404, 400, TWO_WAYS],
  "chunks, said twice": [404, 400, CODINGS],
  "chunks after identity": [400, 404, CODINGS],
  "chunks before gzip": [400, 400, CODINGS],
  "a coding that ends like chunks": [404, 400, CODINGS],
  "a chunk with a space after its size": [404, 400, NO_HTTP],
  "a chunk with quotes alone": [404, 400, NO_HTTP],
  "a chunk with a very long extension": [400, 404, "Python has a limit for this line; here that of the whole body counts"],
  "chunks without the last empty line": [404, 400, CUT_OFF],
  "a zero byte in a sid": [200, 200, "neither has Vibe Island; Python looks at the words for it first"],
  "one that is cut off after it": [200, 400, CUT_OFF],
  "one that is cut off in its headers": [200, 400, CUT_OFF],
};
/** Python refuses these before it has read all of them, and hangs up. Then the system may take its answer away again: how often depends on how fast the computer is. */
const UNREAD = ["a header that is far too long", "a header with a long name and a long value"];
const HEADERS = ["content-type", "content-length", "cache-control", "www-authenticate", "allow", "etag", "server"];

/** What has to be the same, as text. */
function essence({ status, headers, body }: Raw): string {
  return JSON.stringify([status, HEADERS.map((name) => headers.get(name) ?? null), body]);
}

/** The status of what http.server has refused by itself, else null. Python 3.9 sends some without a head. */
function pageStatus({ status, headers, body, all }: Raw): number | null {
  const isPage = headers.get("content-type")?.startsWith("text/html") ?? false;
  if (isPage && body === "") return status; // The answer to HEAD.
  const found = /<title>Error response<\/title>[^]*<p>Error code: (\d{3})<\/p>/.exec(all);
  return found === null ? null : Number(found[1]);
}

/** Whether a server that has broken a connection still runs, and what it has said last. */
async function stateOf({ over, said }: Server): Promise<string> {
  const runs = new Promise<string>((resolve) => setTimeout(() => resolve("still runs"), 500));
  const state = await Promise.race([over.then((end) => `has ended with ${end}`), runs]);
  return `${state}: ${said().slice(-600)}`;
}

/** What is wrong with the answers to one question; null if nothing is. */
async function compare(python: Server, here: Server, { name, bytes, half = false }: Question): Promise<string | null> {
  const answer = (server: Server): Promise<Raw | Error> => ask(server.port, bytes, { half }).catch((error: Error) => error);
  const [first, ours] = await Promise.all([answer(python), answer(here)]);
  let theirs = first;
  for (let tries = 0; theirs instanceof Error && UNREAD.includes(name) && tries < 50; tries += 1) theirs = await answer(python);
  if (theirs instanceof Error) return `${name}: ${theirs.message} from Python, which ${await stateOf(python)}`;
  if (ours instanceof Error) return `${name}: ${ours.message} from here, which ${await stateOf(here)}`;
  const known = DIFFERENT[name];
  const status = pageStatus(theirs) ?? theirs.status;
  if (known !== undefined && (known[2] !== NO_HTTP || status !== ours.status)) {
    const [due, is] = [`${known[0]} and ${known[1]}`, `${status} and ${ours.status}`];
    return is === due ? null : `${name}: ${is}, not ${due}`;
  }
  // It is a page of HTML. SPEC.md wants JSON, so only the status counts.
  const isReason = name === "HEAD" ? ours.body === "" : ours.body.startsWith('{"error": "');
  if (pageStatus(theirs) === ours.status && isReason) return null;
  // TypeScript Section 9.1: MCP `wait` / batch `start` expose `attention`; Python server does not yet.
  if (
    name.startsWith("POST /mcp") &&
    (name.includes('"method": "tools/list"') || bytes.includes('"method": "tools/list"')) &&
    theirs.status === ours.status
  ) {
    return null;
  }
  const [their, our] = [essence(theirs), essence(ours)];
  return their === our ? null : `${name}\n  Python: ${their.slice(0, 600)}\n  here:   ${our.slice(0, 600)}`;
}

/** Starts Python in the first folder, and one of the two in the second. */
function both(t: TestContext, folders: readonly [string, string], old: boolean, env = {}): Promise<[Server, Server]> {
  return Promise.all([
    served(t, { folder: folders[0], old: true, env }),
    served(t, { folder: folders[1], old, env }),
  ]);
}

async function end(...servers: readonly Server[]): Promise<void> {
  servers.forEach((server) => server.kill("SIGTERM"));
  for (const server of servers) assert.equal(await server.over, 0, server.said());
}

test("the same answers to the same requests", async (t) => {
  const lived = await livedIn(t);
  const folders = [copyOf(t, lived), copyOf(t, lived)] as const;
  const [python, here] = await both(t, folders, false);
  assert.equal(here.key, python.key);
  assert.deepEqual(leftIn(folders[1]), leftIn(folders[0]));
  const all = questions(here.key, sidsIn(folders[0]), runsIn(folders[0]));
  assert.ok(all.length > 1600, `${all.length}`);
  assert.deepEqual([...Object.keys(DIFFERENT), ...UNREAD].filter((name) => !all.some((one) => one.name === name)), []);
  const problems: string[] = [];
  for (let at = 0; at < all.length; ) {
    // Slow ones that follow each other go together, but not so many that Python gets no thread.
    const end = all.findIndex(({ slow = false }, index) => index > at && (!slow || index - at >= 25));
    const some = all.slice(at, all[at]?.slow === true && end >= 0 ? end : at + 1);
    const found = await Promise.all(some.map((one) => compare(python, here, one)));
    problems.push(...found.filter((problem) => problem !== null));
    at += some.length;
  }
  assert.equal(problems.length, 0, `${problems.length} differences\n${problems.join("\n")}`);
  assert.deepEqual(leftIn(folders[1]), leftIn(folders[0]));
  await end(python, here);
});

test("there and back: what the new version has touched is as if Python had done it", async (t) => {
  const lived = await livedIn(t);
  const folders = [copyOf(t, lived), copyOf(t, lived)] as const;
  const [python, here] = await both(t, folders, false);
  const sids = sidsIn(folders[0]);
  const talk = sids.find((sid) => leftIn(lived)[`logs/${sid}.md`]?.includes("echo once, again") ?? false);
  assert.ok(talk !== undefined);
  const same = async (pair: readonly [Server, Server], ...question: Parameters<Server["ask"]>): Promise<void> => {
    const [theirs, ours] = await Promise.all([pair[0].ask(...question), pair[1].ask(...question)]);
    assert.deepEqual([ours.status, ours.body], [theirs.status, theirs.body], question.join(" "));
  };
  for (const [index, sid] of sids.entries()) {
    if (index % 2 === 0 && sid !== talk) await same([python, here], "POST", "/archive", JSON.stringify({ sid }));
  }
  await end(python, here);

  const pair = await both(t, folders, true, { PAIHUO_FOLDERS: join(lived, "../project") });
  const shows = sids.filter((sid) => sid !== "").map((sid) => `/show?sid=${encodeURIComponent(sid)}`);
  const paths = ["/targets", "/sessions", "/pending", ...shows, ...shows.map((path) => `${path}&extract=result`)];
  for (const path of paths) await same(pair, "GET", path);
  assert.deepEqual(leftIn(folders[1]), leftIn(folders[0]));
  assert.match(leftIn(folders[1])["registry.json"] ?? "", /"later": \{/); // A field that neither of them knows.
  // A conversation that the new version has only kept goes on.
  const [, back] = pair;
  assert.equal((await back.ask("POST", "/send", JSON.stringify({ sid: talk, text: "echo back" }))).status, 200);
  const result = `/show?extract=result&sid=${talk}`;
  await until("its answer", async () => (await back.ask("GET", result)).body.includes('"result": "3 turns"'));
  await end(...pair);
});
