/** Which machines there are, and what their answers mean. What is done with them is in node-sessions.test.ts. */

import assert from "node:assert/strict";
import * as fs from "node:fs";
import { createServer } from "node:net";
import { join } from "node:path";
import { describe, test } from "node:test";

import { fitted } from "../src/core/fitted.ts";
import { VALUES_MAX, answerIn, failed, noAnswer, passOn, rowsIn, wordsOf } from "../src/core/node-answers.ts";
import type { Told } from "../src/core/node-answers.ts";
import { PACE, askNode } from "../src/core/node-question.ts";
import type { NodeQuestion } from "../src/core/node-question.ts";
import { isRoute } from "../src/core/node-sessions.ts";
import { Nodes, SECOND_HOP } from "../src/core/nodes.ts";
import type { Node } from "../src/core/nodes.ts";
import { RemoteError } from "../src/core/remote.ts";
import { Targets } from "../src/core/targets.ts";
import { HandClock } from "../src/os/clock.ts";
import { isJsonObject, parsePythonJson, writeJson } from "../src/os/json.ts";
import type { JsonObject } from "../src/os/json.ts";
import { countCharacters } from "../src/os/text.ts";
import { Raw } from "./a2a-help.ts";
import { installation } from "./core-help.ts";
import { joined, like, longestMs, until } from "./help.ts";
import { Box, farRunner, me, nodeVectors, said } from "./node-help.ts";
import { freePort } from "./http-help.ts";

const { limits, key } = nodeVectors;
const BOX_ENTRY = { url: "http://127.0.0.1:9/", token_file: "box.key" };
const BOX: Node = { name: "box", url: "http://127.0.0.1:9/", tokenEnv: null, tokenFile: "box.key", allowHttp: false };

function objectIn(text: string): JsonObject {
  const found = parsePythonJson(text);
  assert.ok(isJsonObject(found), text);
  return found;
}

const told = (status: number, text: string): Told => ({ status, said: objectIn(text), isFromNode: true, again: false });

test("the limits are those of the Python version", () => {
  const { NODE_LIST_SEC, NODE_CALL_SEC, NODE_WAIT_SEC, NODE_GRACE_SEC, NODE_RETRY_SEC, WAIT_MISSING_SEC, FANOUT_NODE_ERROR_SEC, FANOUT_FETCH_SEC } = limits;
  const seconds = Object.fromEntries(Object.entries(PACE).map(([name, ms]) => [name, Number(ms) / 1000]));
  assert.deepEqual(seconds, {
    ...{ listMs: NODE_LIST_SEC, callMs: NODE_CALL_SEC, waitMs: NODE_WAIT_SEC, graceMs: NODE_GRACE_SEC, retryMs: NODE_RETRY_SEC },
    ...{ missingMs: WAIT_MISSING_SEC, patienceMs: FANOUT_NODE_ERROR_SEC, fetchMs: FANOUT_FETCH_SEC },
  });
  assert.equal(VALUES_MAX, limits.NODE_VALUES_MAX);
});

describe("nodes.json", () => {
  test("has the nodes that Python finds in it, and the same is said of it", async (t) => {
    for (const { text, found, said: expected } of nodeVectors.configs) {
      const { folder, say, said: lines } = installation(t, null);
      fs.writeFileSync(join(folder, "nodes.json"), text);
      const nodes = new Nodes(new Targets(folder, folder, say), say);
      await nodes.all();
      const read = (await nodes.all()).map(({ name, url, tokenEnv, tokenFile, allowHttp }) => ({ url, token_env: tokenEnv, token_file: tokenFile, allow_http: allowHttp, name }));
      assert.deepEqual(read, JSON.parse(found), text.slice(0, 200));
      assert.equal(lines.map((line) => `${line}\n`).join(""), expected, text.slice(0, 200));
      assert.equal(await nodes.count(), read.length);
    }
  });

  test("whose names stand before a target or a session", async (t) => {
    const { far, nodes, config } = await farRunner(t, { registry: { sessions: nodeVectors.sessions } });
    config({ box: BOX_ENTRY, two: BOX_ENTRY });
    const plain = (found: unknown): unknown => {
      const { node, name, status, body } = (found ?? {}) as { node?: Node; name?: string; status?: number; body?: object };
      return found === null ? null : node === undefined ? [status, body] : [node.name, name];
    };
    const wanted = (found: (typeof nodeVectors.routes)[number]["near_target"]): unknown => (found !== null && "status" in found ? [found.status, JSON.parse(found.body)] : found);
    for (const { name, near_target, near_session, hop_target, hop_session } of nodeVectors.routes) {
      const route = await nodes.route(name);
      assert.deepEqual([plain(route), plain(route && SECOND_HOP)], [wanted(near_target), wanted(hop_target)], name);
      for (const [hop, session] of [[false, near_session], [true, hop_session]] as const) assert.deepEqual(plain(await far.placeOf(name, hop)), wanted(session), `${name} ${hop}`);
    }
  });

  test("is read again each time, and nobody writes to it", async (t) => {
    const { folder, nodes, config } = await farRunner(t);
    assert.deepEqual([await nodes.count(), fs.existsSync(join(folder, "nodes.json"))], [0, false]);
    for (const names of [["a"], ["b", "a"], []]) {
      config(Object.fromEntries(names.map((name) => [name, BOX_ENTRY])));
      assert.deepEqual((await nodes.all()).map(({ name }) => name), names);
    }
  });
});
describe("what a node says", () => {
  test("is a JSON object without its key, or of no use", () => {
    for (const { status, parts, answer, fault } of nodeVectors.answers) {
      const what = `${status} ${JSON.stringify(parts).slice(0, 100)}`;
      // Half a character stands for a byte that is no UTF-8.
      const raw = Buffer.concat(joined(parts).split("\udcff").flatMap((part, n) => (n === 0 ? [] : [Buffer.from([0xff])]).concat(Buffer.from(part))));
      if (fault === null) assert.deepEqual(like(answer, writeJson(answerIn({ status, body: raw }, key))), answer, what);
      else {
        assert.throws(() => answerIn({ status, body: raw }, key), (error) => {
          assert.ok(error instanceof RemoteError, String(error));
          assert.deepEqual([error.message, error.again], [fault.error, fault.again], what);
          return true;
        });
      }
    }
  });

  test("is passed on with the names that count here", () => {
    for (const { status, given, status_now, body } of nodeVectors.passed) {
      const found = passOn(BOX, told(status, given));
      assert.deepEqual([found.status, like(body, writeJson(found.body))], [status_now, body], given.slice(0, 200));
    }
    const page = { sid: "cli-1", markdown: "", items: Array(1000).fill({ text: "x" }) };
    const stdout = fitted(objectIn(JSON.stringify(page)));
    assert.ok(countCharacters(stdout) > limits.MAX_CHARS - 34);
    const { body } = passOn({ ...BOX, name: "n".repeat(32) }, told(200, JSON.stringify({ stdout })));
    assert.ok(countCharacters(String(body["stdout"])) <= limits.MAX_CHARS); // Also with the longer sid.
  });

  test("the rows of its lists, or why there are none", () => {
    for (const { path, status, payload, rows, state } of nodeVectors.lists) {
      const found = rowsIn(BOX, path === "/targets" ? "targets" : "sessions", told(status, payload), (sid) => nodeVectors.sessions[sid] === undefined ? undefined : objectIn(JSON.stringify(nodeVectors.sessions[sid])));
      const what = `${path} ${status} ${payload.slice(0, 100)}`;
      assert.equal(found.state, state, what);
      assert.deepEqual(rows === null ? null : like(rows, writeJson(found.rows)), rows, what);
      if (rows === null) assert.deepEqual(found.rows, []);
    }
  });

  test("in few words, if there is no answer", () => {
    for (const { error, reason, words } of nodeVectors.words) assert.equal(wordsOf(failed(BOX, 502, error, reason, false)), words);
  });

  test("keeps nobody waiting for long, however much there is of it", async () => {
    const many = Buffer.from(`{"a": [${'"x\\\\y",'.repeat(499_998)}0]}`);
    const longest = await longestMs((async () => void answerIn({ status: 200, body: many }, key))());
    assert.ok(longest < 1500, `${longest} ms`); // Of the processor. It takes a tenth of that on a quick one.
  });
});

describe("a question to a node", () => {
  test("what goes wrong with it", async (t) => {
    const { parts, folder, config, nodes } = await farRunner(t);
    const box = await Box.listening(t);
    config({ box, bad: { ...BOX_ENTRY, token_file: "none" }, off: { url: `http://127.0.0.1:${await freePort()}`, token_file: "box.token" }, away: { url: "http://box.example/", token_file: "box.token" } });
    const outcome = async (name: string, path = "/x", more: Partial<NodeQuestion> = {}): Promise<unknown[]> => {
      const { node } = (await nodes.route(`${name}/`)) ?? assert.fail(name);
      const { status, said: found, isFromNode, again } = await askNode(parts, node, { path, limitMs: 5000, ...more });
      assert.equal(found.get("node") ?? "box", isFromNode ? "box" : name);
      return [status, found.get("error"), found.get("stderr"), again, isFromNode];
    };
    box.script("/x", new Raw()).script("/401", said(401, { error: "x" })).script("/500", said(500, { error: "x" })).script("/503", new Raw(503, "starting"));
    box.script("/large", new Raw(200, `"${"x".repeat(limits.REMOTE_ANSWER_MAX)}"`)).script("/slow", () => new Promise<never>(() => undefined));
    const notSure = limits.NODE_MAY_RUN;
    const [unreachable, invalid, none] = ["node unreachable", "invalid answer from node", "no answer from node"];
    assert.deepEqual(await outcome("off", "/x", { notSure }), [502, unreachable, "cannot connect: Connection refused", true, false]);
    assert.deepEqual(await outcome("bad", "/x", { notSure }), [502, unreachable, "token_file cannot be read: No such file or directory", false, false]);
    assert.match(String(await outcome("away")), /^502,node unreachable,a token does not go to another machine over plain http/);
    const lost = "Remote end closed connection without response";
    assert.deepEqual([await outcome("box"), await outcome("box", "/x", { notSure })], [[504, none, lost, true, false], [504, none, `${lost}; ${notSure}`, true, false]]);
    assert.deepEqual(await outcome("box", "/slow", { limitMs: 500 }), [504, none, "timed out", true, false]);
    assert.deepEqual(await outcome("box", "/large", { notSure }), [502, invalid, `the answer is larger than ${limits.REMOTE_ANSWER_MAX} bytes; ${notSure}`, false, false]);
    assert.deepEqual(await outcome("box", "/503"), [502, invalid, "not a JSON object (HTTP 503)", true, false]);
    assert.deepEqual(await outcome("box", "/401", { notSure }), [502, "node refused the key", undefined, false, false]);
    assert.deepEqual(await outcome("box", "/500"), [500, "x", undefined, false, true]);
    // The end of paihuo. Of a task that has gone out nobody knows then whether it runs.
    const ends = new AbortController();
    const cut = [outcome("box", "/slow", { signal: ends.signal }), outcome("box", "/slow", { signal: ends.signal, notSure })];
    setTimeout(() => ends.abort(), 100);
    assert.deepEqual(await Promise.all(cut), [[503, "paihuo is stopping", undefined, false, false], [504, none, `paihuo is stopping; ${notSure}`, false, false]]);
    assert.ok(fs.existsSync(join(folder, "box.token")));
  });

  test("has only so long for the connection as a wait gives it", async (t) => {
    const clock = new HandClock();
    const { parts, config, nodes } = await farRunner(t, { clock });
    const port = await freePort();
    // It takes the connection, but there is no word of TLS.
    const silent = createServer((socket) => socket.on("error", () => undefined)).listen(port, "127.0.0.1");
    t.after(() => silent.close());
    config({ box: await Box.listening(t), mute: { url: `https://127.0.0.1:${port}`, token_file: "box.token" } });
    const { node } = (await nodes.route("mute/")) ?? assert.fail();
    let status = 0;
    const asked = askNode(parts, node, { path: "/x", limitMs: 60_000, connectMs: 1000 }).then((found) => ((status = found.status), found.said.get("stderr")));
    await until("it is there", () => new Promise((resolve) => silent.getConnections((_, count) => resolve(count === 1))));
    await clock.advance(1000);
    await until("it has given up, and no more time has passed", () => status === 502);
    assert.equal(await asked, "cannot connect: timed out");
  });

  test("says why in the words of the Python version", () => {
    for (const { reason, again, how, has_connected, plain, not_sure } of nodeVectors.faults) {
      const error = new RemoteError(reason, { again, how: how as "" });
      for (const [notSure, wanted] of [["", plain], [limits.NODE_MAY_RUN, not_sure]] as const) {
        const found = noAnswer(BOX, error, has_connected, notSure, key);
        assert.deepEqual([found.status, writeJson(found.said), found.again, wordsOf(found)], [wanted.status, wanted.body, wanted.again, wanted.words]);
      }
    }
  });

  test("goes out as that of the Python version", async (t) => {
    const { folder, far, config } = await farRunner(t);
    const box = await Box.listening(t);
    const answer = { activity: "done", found: false, stdout: '{"sessions": [], "targets": []}' };
    for (const path of new Set(nodeVectors.requests.map((one) => one.path.split("?", 1)[0] ?? ""))) box.script(path, answer);
    fs.writeFileSync(join(folder, "box.key"), "k-1");
    config({ box: { url: `${box.url}/sub//`, token_file: "box.key" } });
    const route = (await far.placeOf("box/x", false)) ?? assert.fail();
    assert.ok(isRoute(route));
    const task = { target: "box/cli:a", run: "r", fields: objectIn('{"text": " do it \\n\u6d3e", "report": [1], "folder": "~/x", "model": null, "effort": 5.0}') };
    const fields = objectIn('{"text": "more", "steer": "yes", "model": "m", "effort": "e"}');
    const page = { limit: null, offset: 0, extract: "" };
    const calls: Readonly<Record<string, () => Promise<unknown>>> = {
      start: () => far.start({ ...route, name: "cli:a" }, task),
      "start, nothing but a target": () => far.start({ ...route, name: "x" }, { target: "box/x", run: null, fields: new Map() }),
      send: () => far.post(me, "/send", "box/cli-1", fields),
      "send, only the text": () => far.post(me, "/send", "box/a b", objectIn('{"text": "x"}')),
      stop: () => far.post(me, "/stop", "box/cli-1"),
      archive: () => far.post(me, "/archive", "box/cli-1"),
      resume: () => far.post(me, "/resume", "box/cli-1"),
      show: () => far.show(me, "box/cli-1", page),
      "show, all": () => far.show(me, "box/x&limit=9 y#z?\u00fc%41+", { limit: 0, offset: 7, extract: "re sult" }),
      "show, page": () => far.show(me, "box/cli-1", { ...page, limit: 3 }),
      result: () => far.conclusions(me, [{ ...route, name: "cli-1" }]),
      wait: () => far.wait(me, "box/a~b_c.d-e*(f)", 5),
      targets: () => far.list(me, "targets"),
      sessions: () => far.list(me, "sessions"),
      pending: () => far.list(me, "pending"),
    };
    assert.deepEqual(Object.keys(calls), nodeVectors.requests.map(({ name }) => name));
    for (const { name, method, path, body, headers } of nodeVectors.requests) {
      box.heard.length = 0;
      await calls[name]?.();
      const [heard, ...others] = box.heard;
      assert.deepEqual([heard?.method, heard?.path, heard?.body, others.length], [method, path, body ?? "", 0], name);
      for (const [header, value] of Object.entries(headers)) assert.equal(heard?.headers[header.toLowerCase()], value, `${name}: ${header}`);
    }
    box.heard.length = 0;
    await far.show(me, "box/x", { ...page, limit: Infinity });
    assert.equal(box.asked("/sub/show")[0]?.["limit"], String(Number.MAX_SAFE_INTEGER));
  });
});
