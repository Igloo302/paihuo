/** The sessions with a2a: targets. What an answer means is in a2a-words.test.ts, and what goes out in a2a-agent.test.ts. */

import assert from "node:assert/strict";
import * as fs from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { A2aAgent } from "../src/core/a2a-agent.ts";
import { remoteIn } from "../src/core/a2a-remote.ts";
import { NOT_SURE } from "../src/core/a2a-turn.ts";
import { archive } from "../src/core/archive.ts";
import type { Answer } from "../src/core/answer.ts";
import { endAllIn } from "../src/core/places.ts";
import { rowsOf } from "../src/core/session.ts";
import { systemClock } from "../src/os/clock.ts";
import type { Clock } from "../src/os/clock.ts";
import { replaceFile } from "../src/os/files.ts";
import type { JsonObject } from "../src/os/json.ts";
import { Far, Fault, Raw, a2aRunner, a2aVectors, holds, message, task } from "./a2a-help.ts";
import type { A2aOptions, A2aRunner, Reply } from "./a2a-help.ts";
import { nobody } from "./cli-help.ts";
import { entryOf } from "./core-help.ts";
import { until } from "./help.ts";
import { HandDisk, full, turn } from "./store-help.ts";

const WORKING = task("working");
const FINE: Answer = { status: 200, body: { exit_code: 0, stdout: "", stderr: "" } };
const refused = (status: number, error: string): Answer => ({ status, body: { error } });
const EXPIRED = refused(410, "a2a session expired");
const UUID = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}";
/** For who holds a request, and lets it go. */
const gate = () => Promise.withResolvers<void>();

async function begun(t: TestContext, options: A2aOptions & { version?: string; target?: object } = {}): Promise<A2aRunner & { far: Far }> {
  const { version = "1.0", target = {}, ...others } = options;
  const [place, far] = [await a2aRunner(t, others), await Far.listening(t, { version })];
  far.script("SendMessage", task("completed", { outputs: ["RESULT: done"], old: far.old }));
  place.targets([far, target]);
  return { ...place, far };
}

/** (contextId, taskId) of every message. */
const threads = (far: Far): unknown[] => far.messages().map(({ contextId, taskId }) => [contextId, taskId]);

describe("a turn", () => {
  test("goes from the message over the state of its task to its end, in both versions", async (t) => {
    for (const version of ["1.0", "0.3"]) {
      const { far, a2a, end, entry, logOf, store } = await begun(t, { version });
      const { old } = far;
      const own = { contextId: "its-own", old };
      far.script("SendMessage", task("submitted", own)).script("GetTask", task("working", { ...own, note: "I look" }), task("completed", { ...own, outputs: ["It works.\nRESULT: fine "] }));
      const { status, body } = await a2a.start({ name: "far", text: "hello \u{1f600}", run: "nightly" });
      const sid = String(body["sid"]);
      assert.match(sid, new RegExp(`^a2a-${UUID}$`));
      assert.deepEqual([status, body], [200, { exit_code: 0, stdout: `{"sid": "${sid}"}`, stderr: "", sid, run: "nightly" }]);
      const { remote, at, duration_sec: spent, ...others } = entry(sid);
      assert.deepEqual(await end(sid), ["waiting_for_input", "fine", "It works.\nRESULT: fine "]);
      assert.ok(typeof at === "string" && spent === undefined && remote !== undefined);
      assert.deepEqual(others, { target: "a2a:far", run: "nightly", kind: "a2a", activity: "processing", result: "", preview: "hello \u{1f600}", expired: false });
      // The order of the fields is that of paihuo.py.
      const names = "target run at kind activity result preview expired remote attention settled duration_sec process_exit_code";
      assert.equal([...(store.get(sid)?.keys() ?? [])].join(" "), names);
      const { preview, attention, settled, process_exit_code: exit } = entry(sid);
      assert.deepEqual([preview, attention, settled, exit], ["It works.\nRESULT: fine ", "", true, null]);
      const kept = { path: "/rpc", version, tenant: "", url: far.url, context: "its-own", task: "task-1", open: false };
      assert.deepEqual(entry(sid)["remote"], kept);
      assert.deepEqual(Object.keys(entry(sid)["remote"] as object), Object.keys(kept));
      assert.equal(far.calls(old ? "tasks/get" : "GetTask").length, 2);
      assert.equal(logOf(sid), "It works.\nRESULT: fine ");
    }
  });

  test("ends as its task does", async (t) => {
    const { far, ends, entry, store } = await begun(t);
    far.script("CancelTask", task("canceled"));
    for (const [state, note, activity, result] of [
      ["completed", "RESULT: ok", "waiting_for_input", "ok"], ["completed", "RESULT: FAIL no", "waiting_for_input", "FAIL no"], ["completed", "fine", "waiting_for_input", null],
      ["completed", "RESULT:", "waiting_for_input", ""], ["failed", "disk\n full", "failed", "FAIL disk full"], ["rejected", undefined, "failed", "FAIL rejected"],
      ["auth-required", "log in at x", "failed", "FAIL auth required: log in at x"], ["canceled", "bye", "failed", "FAIL canceled by the remote agent: bye"],
      ["input-required", "Which?", "waiting_for_input", null],
    ] as const) {
      const answer = note === undefined ? task(state) : task(state, { note });
      assert.deepEqual(await ends(far, answer), [activity, result, note ?? ""], state);
      const [sid = ""] = store.sids().slice(-1);
      assert.equal(entry(sid)["attention"], state === "input-required" ? "input-required" : "");
      assert.equal(entry(sid)["preview"], note ?? "hello");
    }
    assert.deepEqual(await ends(far, message("Hi.\nRESULT: greeted")), ["waiting_for_input", "greeted", "Hi.\nRESULT: greeted"]);
    // Only the one who waits for a login is told to give up.
    assert.deepEqual(far.calls("CancelTask"), [{ id: "task-1" }]);
  });

  test("keeps no more than fits of what the agent says", async (t) => {
    const { far, ends, store, entry } = await begun(t);
    const { ACP_TURN_MAX: most, REMOTE_FIELD_MAX: field } = a2aVectors.limits;
    // The conclusion counts also where the log ends before it.
    const [, result, log] = await ends(far, task("completed", { outputs: [`${"\u00e9".repeat(1_100_000)}\nRESULT: x`] }));
    assert.equal(result, "x");
    assert.equal(log, `${"\u00e9".repeat(most / 2)}\n[truncated at 2MB]\n`);
    const [, long, whole] = await ends(far, message(`RESULT: ${"\u{1f600}".repeat(50_000)}`));
    assert.deepEqual([long, whole.length], ["\u{1f600}".repeat(field), 100_008]);
    const [sid = ""] = store.sids().slice(-1);
    assert.equal(String(entry(sid)["preview"]), `RESULT: ${"\u{1f600}".repeat(72)}`);
  });

  test("shows what the agent has said so far", async (t) => {
    const { far, start, end, store, logOf } = await begun(t);
    const { promise, resolve } = gate();
    far.script("SendMessage", task("working", { note: "I begin" })).script("GetTask", task("working", { outputs: ["It "] }), async () => {
      await promise;
      return task("completed", { outputs: ["It works."] });
    });
    const sid = await start();
    await until("some of it is there", () => logOf(sid) === "It ");
    const [row] = rowsOf(store);
    const { duration_sec: _spent, createdAt: _at, ...others } = row ?? {};
    const known = { sid, agent: "a2a:far", activity: "processing", attention: "", project: "", preview: { user: "hello" }, mine: true, kind: "a2a", target: "a2a:far", result: "", process_exit_code: null };
    assert.deepEqual(others, known);
    resolve();
    assert.deepEqual(await end(sid), ["waiting_for_input", null, "It works."]);
  });

  test("has a time of its own: that for the card does not count", async (t) => {
    const { far, start, end, entry } = await begun(t);
    const [card = null] = [...far.cards.values()];
    far.cards.set("/.well-known/agent-card.json", () => new Promise((resolve) => setTimeout(resolve, 1000, card as object)));
    const began = performance.now();
    const sid = await start();
    await end(sid);
    const spent = Number((entry(sid)["duration_sec"] as { value: number }).value);
    assert.ok(spent <= (performance.now() - began) / 1000 - 0.9, String(spent));
  });

  test("writes down how the agent calls the conversation before it asks again", async (t) => {
    const { far, start, end, readRegistry } = await begun(t);
    let atThatTime = "";
    far.script("SendMessage", task("working", { contextId: "its-own" })).script("GetTask", async () => {
      atThatTime ||= readRegistry(); // A crash at this moment must not lose it.
      return task("completed");
    });
    await end(await start());
    assert.match(atThatTime, /"context": "its-own",\s+"task": "task-1"/);
  });
});

describe("what goes wrong", () => {
  test("before the message went out: there is no session, and its place is free", async (t) => {
    const { far, a2a, store, folder, targets, readRegistry } = await begun(t, { most: 1, environment: { TOKEN: "t-1" }, target: { token_env: "TOKEN" } });
    const start = () => a2a.start({ name: "far", text: "x", run: "r" });
    const failed = (stderr: string): Answer => ({ status: 502, body: { error: "a2a start failed", stderr, exit_code: 1, stdout: "" } });
    far.cards.set("/.well-known/agent-card.json", { url: "/", preferredTransport: "t-1" });
    assert.deepEqual(await start(), failed("no JSON-RPC interface of version 1 or 0.3 (offered: [token] 0.3)"));
    far.cards.clear();
    assert.deepEqual(await start(), failed(`no Agent Card under ${far.url} (HTTP 404)`));
    targets([far, { token_env: "NONE" }]);
    assert.deepEqual(await start(), failed("the environment variable named in token_env is not set"));
    targets({ name: "far", url: "http://x", token: "t-1" });
    assert.deepEqual(await start(), refused(400, "unknown a2a target"));
    assert.deepEqual([store.sids(), fs.readdirSync(join(folder, "logs")), readRegistry()], [[], [], "{}"]);
    far.close();
    targets(far);
    const { status, body } = await start();
    assert.match(`${status} ${body["stderr"]}`, /^502 cannot connect: Connection refused$/);
  });

  test("with the disk at the start: the message does not go out", async (t) => {
    let isFull = false;
    const disk = (path: string, text: string): Promise<void> => (isFull ? Promise.reject(full()) : replaceFile(path, text));
    const { far, a2a, store, start, end, entry } = await begun(t, { disk, most: 1 });
    const sid = await start();
    await end(sid);
    const before = entry(sid);
    isFull = true;
    const { status, body } = await a2a.start({ name: "far", text: "x", run: null });
    assert.deepEqual([status, body["error"], body["stderr"]], [502, "a2a start failed", "[Errno 28] No space left on device"]);
    await assert.rejects(a2a.send(sid, "more"), { code: "ENOSPC" });
    assert.deepEqual([far.messages().length, entry(sid), store.sids()], [1, before, [sid]]);
    isFull = false;
    assert.deepEqual(await a2a.send(sid, "more"), { status: 200, body: { ...FINE.body, sid } });
    await end(sid);
  });

  test("with the message: it is never sent again", async (t) => {
    const { far, ends } = await begun(t);
    const unsure = /^FAIL no answer: .+; the remote agent may still be working$/;
    for (const [reply, words] of [
      [new Fault(-32603, "boom"), "FAIL boom (-32603)"], [new Fault(-32004, "not now", 400), "FAIL not now (-32004)"], [new Raw(401, "{}"), "FAIL auth rejected (HTTP 401)"],
      [new Raw(503, "{}"), "FAIL HTTP 503"], [new Raw(302, "", { Location: "/x" }), "FAIL redirect to another address is not followed (HTTP 302)"], [new Raw(200, "<html>"), "FAIL invalid answer: not JSON"],
      [{ messageId: "x" }, "FAIL invalid answer: neither a task nor a message"], [new Raw(200, " ".repeat(5_000_001)), "FAIL the answer is larger than 5000000 bytes"], [new Raw(), unsure],
      [new Raw(200, '{"jsonrpc"', { "Content-Length": "500" }), unsure],
    ] as const) {
      const before = far.messages().length;
      const [activity, result, log] = await ends(far, reply);
      if (words instanceof RegExp) assert.match(String(result), words);
      else assert.equal(result, words);
      assert.deepEqual([activity, log, far.messages().length], ["failed", "", before + 1]);
    }
  });

  test("with a question for the task: five times it does not count", async (t) => {
    const { far, ends } = await begun(t);
    const bad = [new Raw(503), new Raw(429), new Raw(), new Fault(-32603, "busy", 500), new Raw(502)];
    const done = task("completed", { outputs: ["x"] });
    const polled = (...replies: Reply[]) => {
      far.script("GetTask", ...replies);
      far.heard.length = 0;
      return ends(far, WORKING);
    };
    assert.equal((await polled(...bad, WORKING, ...bad, done))[2], "x");
    assert.deepEqual([await polled(...bad, new Raw(503), done), far.calls("GetTask").length], [["failed", "FAIL HTTP 503", ""], 6]);
    for (const [reply, words] of [
      [new Fault(-32001, "Task not found"), "the remote agent no longer knows the task"], [new Fault(-32603, "boom"), "boom (-32603)"], [new Raw(401), "auth rejected (HTTP 401)"],
      [new Raw(200, "x"), "invalid answer: not JSON"], [5 as never, "invalid answer: neither a task nor a message"],
    ] as const) {
      assert.deepEqual([await polled(reply, done), far.calls("GetTask").length], [["failed", `FAIL ${words}`, ""], 1]);
    }
  });

  test("with the log: the agent is asked to stop, unless it is over, and its conclusion counts all the same", async (t) => {
    const none = "FAIL paihuo cannot write: Is a directory";
    for (const [answer, canceled, activity, result] of [
      [WORKING, 1, "failed", none], [task("completed", { outputs: ["x"] }), 0, "failed", none], [task("input-required", { note: "RESULT: x" }), 1, "failed", none],
      [task("completed", { outputs: ["It works.\nRESULT: x"] }), 0, "waiting_for_input", "x"], [task("failed", { note: "no" }), 0, "failed", "FAIL no"],
    ] as const) {
      const place = await begun(t);
      place.far.script("SendMessage", answer).script("GetTask", WORKING).script("CancelTask", task("canceled"));
      const unlisten = place.store.on(({ sid, why }) => void (why === "begin" && fs.mkdirSync(place.log(`${sid}.md`))));
      const sid = await place.start();
      await until("its end", () => !place.store.isRunning(sid));
      unlisten();
      assert.deepEqual([place.entry(sid)["activity"], place.entry(sid)["result"]], [activity, result]);
      assert.equal(place.far.calls("CancelTask").length, canceled);
      // Nobody else would say that the log is missing.
      assert.deepEqual(place.told, result === none ? [] : [`cannot write a log: [Errno 21] Is a directory: '${place.log(`${sid}.md`)}'`]);
      fs.rmdirSync(place.log(`${sid}.md`));
    }
  });

  test("with the disk during the turn, and at its end", async (t) => {
    let isFull = false;
    const disk = (path: string, text: string): Promise<void> => (isFull ? Promise.reject(full()) : replaceFile(path, text));
    const { far, start, store, entry, parts, readRegistry, logOf } = await begun(t, { disk });
    far.script("CancelTask", task("canceled")).script("SendMessage", async () => {
      isFull = true;
      return WORKING;
    });
    const sid = await start();
    await until("its end", () => !store.isRunning(sid));
    assert.deepEqual([entry(sid)["result"], far.calls("CancelTask").length], ["FAIL paihuo cannot write: No space left on device", 1]);
    isFull = false;
    // The conclusion that is there already is not lost: it is written later.
    far.script("SendMessage", async () => {
      isFull = true;
      return task("completed", { outputs: ["RESULT: x"] });
    });
    const other = await start();
    await until("its end", () => !store.isRunning(other));
    await until("its place is free", () => parts.remotes.get(other) === undefined);
    assert.deepEqual([entry(other)["activity"], entry(other)["result"], logOf(other)], ["waiting_for_input", "x", "RESULT: x"]);
    assert.doesNotMatch(readRegistry(), /"result": "x"/);
    isFull = false;
    await store.saved();
    assert.match(readRegistry(), /"result": "x"/);
  });

  test("in our own code: the turn has an end all the same", async (t) => {
    const place = await begun(t);
    place.far.script("SendMessage", WORKING);
    const { logs } = place.parts;
    Object.assign(logs, { output: () => { throw new TypeError("a mistake"); } });
    const sid = await place.start();
    await until("its end", () => !place.store.isRunning(sid));
    assert.equal(place.entry(sid)["result"], "FAIL internal error");
    assert.match(place.told.join("\n"), /a mistake/);
    assert.equal(place.a2a.runs(sid), false);
  });
});

describe("limits", () => {
  test("the time of a turn, whatever the agent does", async (t) => {
    const { far, ends, entry, store } = await begun(t, { target: { timeout: 1 } });
    const half = task("working", { outputs: ["half"] });
    far.script("GetTask", half).script("CancelTask", task("canceled"));
    assert.deepEqual(await ends(far, half), ["failed", "FAIL timeout after 1s", "half"]);
    const [sid = ""] = store.sids();
    assert.ok(Number((entry(sid)["duration_sec"] as { value: number }).value) >= 1);
    // One that holds the message does not say which task it is.
    assert.deepEqual(await ends(far, holds), ["failed", "FAIL timeout after 1s", `${NOT_SURE}\n`]);
    far.script("GetTask", holds);
    assert.deepEqual(await ends(far, WORKING), ["failed", "FAIL timeout after 1s", ""]);
    assert.equal(far.calls("CancelTask").length, 2);
  });

  test("an agent that is slow to tell about its task may be busy with it: only the time of the turn counts", async (t) => {
    const { far, ends } = await begun(t, { pace: { callMs: 60 } });
    // More often than any other failure may happen. Each question waits longer than the one before it.
    far.script("GetTask", holds, holds, holds, holds, holds, holds, task("completed", { outputs: ["RESULT: x"] }));
    const began = performance.now();
    assert.deepEqual(await ends(far, WORKING), ["waiting_for_input", "x", "RESULT: x"]);
    assert.ok(performance.now() - began >= 60 * 63);
    assert.equal(far.calls("GetTask").length, 7);
  });

  test("the pause between two questions grows up to a limit", async (t) => {
    const waits: number[] = [];
    const clock: Clock = { now: () => systemClock.now(), date: () => systemClock.date(), after: (ms, call) => (waits.push(ms), systemClock.after(ms, call)) };
    const { far, ends } = await begun(t, { clock, pace: { pollMs: 8, pollMaxMs: 20 } });
    far.script("GetTask", WORKING, WORKING, WORKING, WORKING, WORKING, task("completed"));
    await ends(far, WORKING);
    assert.deepEqual(waits.filter((ms) => ms <= 20), [8, 12, 18, 20, 20, 20]);
  });

  test("four turns at once; a session without one needs no place", async (t) => {
    const { far, a2a, start, end } = await begun(t);
    const idle = await start();
    await end(idle);
    far.script("SendMessage", WORKING).script("GetTask", WORKING).script("CancelTask", task("canceled"));
    const busy = await Promise.all([start(), start(), start(), start()]);
    const none = refused(429, "a2a concurrency limit");
    assert.deepEqual([await a2a.start({ name: "far", text: "x", run: null }), await a2a.send(idle, "x")], [none, none]);
    assert.deepEqual(await a2a.start({ name: "none", text: "x", run: null }), refused(400, "unknown a2a target")); // It would not help to wait.
    assert.deepEqual(await a2a.send(busy[0], "x"), refused(409, "a2a turn in progress"));
    assert.deepEqual(await a2a.stop(busy[0]), FINE);
    assert.equal((await a2a.send(idle, "x")).status, 200);
    await Promise.all([...busy, idle].map((sid) => a2a.stop(sid)));
  });

  test("whoever stands in line begins with the config as it is then", async (t) => {
    const { far, a2a, start, targets, end } = await begun(t, { most: 1 });
    far.script("SendMessage", WORKING).script("GetTask", WORKING).script("CancelTask", task("canceled"));
    const first = await start();
    let joined = 0;
    const wait = (ms: number): Promise<Answer> => a2a.start({ name: "far", text: "second", run: null }, { ms, joined: () => (joined += 1) });
    assert.deepEqual([await wait(20), joined], [refused(429, "a2a concurrency limit"), 1]);
    const second = wait(20_000);
    await until("it stands in line", () => joined === 2);
    const other = (await Far.listening(t)).script("SendMessage", task("completed", { outputs: ["elsewhere"] }));
    targets(other);
    await a2a.stop(first);
    const { status, body } = await second;
    assert.equal(status, 200);
    assert.equal((await end(String(body["sid"])))[2], "elsewhere");
    other.script("SendMessage", WORKING).script("GetTask", WORKING);
    const third = await start();
    const fourth = wait(20_000);
    await until("it stands in line", () => joined === 3);
    targets();
    await a2a.stop(third);
    assert.deepEqual(await fourth, refused(400, "unknown a2a target"));
    assert.equal(a2a.runs(third), false);
  });
});

describe("the next message", () => {
  test("goes on in the context, but not with a task that is over", async (t) => {
    for (const version of ["1.0", "0.3"]) {
      const { far, a2a, start, end, entry } = await begun(t, { version });
      far.script("SendMessage", task("completed", { outputs: ["old\nRESULT: 1"], old: far.old }), task("completed", { outputs: ["two"], old: far.old }));
      const sid = await start("one");
      assert.equal((await end(sid))[1], "1");
      const { status, body } = await a2a.send(sid, "two");
      assert.deepEqual([status, body], [200, { ...FINE.body, sid }]);
      assert.deepEqual(await end(sid), ["waiting_for_input", null, "two"]);
      const [context] = threads(far)[0] as [string];
      assert.match(context, new RegExp(`^${UUID}$`));
      assert.deepEqual(threads(far), [[context, undefined], [context, undefined]]);
      assert.equal(far.heard.filter(({ method }) => method === "GET").length, 1); // The card is read only once.
      assert.equal(entry(sid)["preview"], "two");
    }
  });

  test("uses the context that the agent has chosen, and none that it has refused", async (t) => {
    const { far, a2a, start, end } = await begun(t);
    for (const answer of [task("completed", { contextId: "its-own" }), { ...message("x"), contextId: "its-own" }]) {
      far.script("SendMessage", answer);
      const sid = await start();
      await end(sid);
      await a2a.send(sid, "more");
      await end(sid);
      assert.deepEqual(threads(far).at(-1), ["its-own", undefined]);
    }
    const mute = { ...message("x"), contextId: undefined };
    far.script("SendMessage", new Fault(-32602, "unknown context"), mute);
    const sid = await start();
    assert.equal((await end(sid))[0], "waiting_for_input");
    await a2a.send(sid, "more");
    assert.equal((await end(sid))[0], "waiting_for_input");
    assert.deepEqual(threads(far).slice(-3).map((one) => typeof (one as unknown[])[0]), ["string", "undefined", "undefined"]);
  });

  test("leaves nothing of the turn before it, also while the agent says nothing", async (t) => {
    const { far, a2a, start, end, entry, logOf, store } = await begun(t);
    far.script("SendMessage", task("completed", { outputs: ["old text\nRESULT: old"] }), holds);
    const sid = await start();
    await end(sid);
    await a2a.send(sid, "more");
    const { activity, result, settled, attention, preview } = entry(sid);
    assert.deepEqual([activity, result, settled, attention, preview, logOf(sid)], ["processing", "", false, "", "old text\nRESULT: old", ""]);
    assert.equal(rowsOf(store)[0]?.["result"], "");
    await a2a.stop(sid);
  });

  test("comes after a failed turn too, and only one of several at once", async (t) => {
    const { far, a2a, start, end } = await begun(t);
    far.script("SendMessage", new Fault(-32603, "busy"), task("completed", { outputs: ["RESULT: ok"] }));
    const sid = await start();
    assert.equal((await end(sid))[1], "FAIL busy (-32603)");
    const answers = await Promise.all(Array.from({ length: 6 }, () => a2a.send(sid, "again")));
    assert.deepEqual(answers.map(({ status }) => status).toSorted(), [200, 409, 409, 409, 409, 409]);
    assert.equal((await end(sid))[1], "ok");
    assert.equal(far.messages().length, 2);
  });

  test("is refused if the target is gone or has moved, or without its token", async (t) => {
    const { far, a2a, start, end, targets, entry } = await begun(t, { environment: { TOKEN: "t-1" } });
    const sid = await start();
    await end(sid);
    const before = entry(sid);
    const gone = refused(410, "a2a target is gone");
    for (const url of [null, `https://127.0.0.1:${far.port}`, `http://localhost:${far.port}`, "http://127.0.0.1:9/", "http://127.0.0.1/"]) {
      targets(...(url === null ? [] : [{ name: "far", url }]));
      assert.deepEqual(await a2a.send(sid, "x"), gone, String(url));
    }
    targets([far, { token_env: "NONE" }]);
    const { status, body } = await a2a.send(sid, "x");
    assert.deepEqual([status, body["error"], body["stderr"]], [502, "a2a send failed", "the environment variable named in token_env is not set"]);
    assert.deepEqual([entry(sid), far.messages().length, a2a.runs(sid)], [before, 1, false]);
    targets([far, { url: `HTTP://127.0.0.1:0${far.port}/other/path`, token_env: "TOKEN" }]);
    assert.equal((await a2a.send(sid, "x")).status, 200);
    await end(sid);
    assert.equal(far.heard.at(-1)?.headers.authorization, "Bearer t-1");
  });

  test("an entry that somebody has changed by hand", async (t) => {
    const good = { path: "/rpc", version: "1.0", tenant: "", url: "http://127.0.0.1:1/", context: "", task: "", open: false };
    assert.deepEqual(remoteIn(entryOf({ remote: good })), good);
    const odd = [undefined, 5, {}, { ...good, path: "rpc" }, { ...good, path: "/a b" }, { ...good, version: "2.0" }, { ...good, url: "x" }, { ...good, task: null }, { ...good, context: 5 }];
    const sessions = Object.fromEntries(odd.map((remote, n) => [`a2a-odd-${n}`, { target: "a2a:far", kind: "a2a", activity: "waiting_for_input", ...(remote === undefined ? {} : { remote }) }]));
    for (const remote of odd) assert.equal(remoteIn(entryOf(remote === undefined ? {} : { remote })), null, JSON.stringify(remote));
    const { a2a } = await begun(t, { registry: { sessions } });
    for (const sid of Object.keys(sessions)) {
      assert.deepEqual(await a2a.send(sid, "x"), refused(410, "a2a target is gone"), sid);
      assert.deepEqual(await a2a.stop(sid), FINE);
      assert.deepEqual(await a2a.send(sid, "x"), EXPIRED);
    }
  });

  test("keeps what a later version has written into the entry", async (t) => {
    const { far, a2a, start, end, entry, store } = await begun(t);
    far.script("SendMessage", task("working", { contextId: "its-own" })).script("GetTask", task("completed"));
    const sid = await start();
    await end(sid);
    const remote = store.get(sid)?.get("remote") as JsonObject;
    store.change(sid, "progress", { later: 1, remote: new Map([...remote, ["later", [1]]]) });
    await a2a.send(sid, "more");
    await end(sid);
    assert.deepEqual([entry(sid)["later"], (entry(sid)["remote"] as { later: unknown }).later], [1, [1]]);
  });

  test("does not go out if the clean-up comes just before it", async (t) => {
    const { far, a2a, start, end, store, parts } = await begun(t);
    const sid = await start();
    await end(sid);
    const { targets, queue } = parts;
    const find = targets.a2aTarget.bind(targets);
    t.mock.method(targets, "a2aTarget", async (name: string) => {
      await queue.run(sid, () => store.record(sid, "expire", { expired: true, removed: true }));
      return find(name);
    });
    assert.deepEqual(await a2a.send(sid, "more"), EXPIRED);
    assert.deepEqual([far.messages().length, a2a.runs(sid)], [1, false]);
  });
});

describe("a question of the agent", () => {
  const ASKS = task("input-required", { note: "Which branch?" });
  const DONE = task("completed", { outputs: ["RESULT: merged"] });
  const isAsking = ({ entry }: A2aRunner, sid: string): unknown => [entry(sid)["attention"], (entry(sid)["remote"] as { open: boolean }).open];

  async function asked(t: TestContext, options: Parameters<typeof begun>[1] = {}) {
    const place = await begun(t, options);
    place.far.script("SendMessage", ASKS);
    const sid = await place.start();
    assert.deepEqual(await place.end(sid), ["waiting_for_input", null, "Which branch?"]);
    assert.deepEqual(isAsking(place, sid), ["input-required", true]);
    return { ...place, sid };
  }

  test("is answered by the next message, with the task", async (t) => {
    const place = await asked(t);
    const { far, a2a, end, sid } = place;
    far.script("SendMessage", WORKING, DONE).script("GetTask", WORKING, DONE);
    assert.equal((await a2a.send(sid, "main")).status, 200);
    assert.deepEqual(isAsking(place, sid), ["", false]);
    assert.deepEqual(await end(sid), ["waiting_for_input", "merged", "RESULT: merged"]);
    await a2a.send(sid, "more");
    await end(sid);
    const [context] = threads(far)[0] as [string];
    assert.deepEqual(threads(far), [[context, undefined], [context, "task-1"], [context, undefined]]);
  });

  test("stays open as long as the agent surely has no answer", async (t) => {
    const moved = "redirect to another address is not followed (HTTP 302)";
    for (const [reply, reason] of [
      [new Raw(503), "HTTP 503"], [new Raw(429), "HTTP 429"], [new Raw(401), "auth rejected (HTTP 401)"], [new Raw(404), "HTTP 404"], [new Raw(302), moved],
      [new Fault(-32000, "busy", 503), "busy (-32000)"], [null, "cannot connect: Connection refused"],
    ] as const) {
      const place = await asked(t);
      const { a2a, end, entry, sid } = place;
      let { far } = place;
      if (reply === null) far.close();
      else far.script("SendMessage", reply);
      await a2a.send(sid, "main");
      assert.deepEqual(await end(sid), ["failed", `FAIL ${reason}`, "Which branch?"]);
      assert.deepEqual([isAsking(place, sid), entry(sid)["preview"]], [["input-required", true], "Which branch?"]);
      if (reply === null) far = await Far.listening(t, { port: Number(new URL(String((entry(sid)["remote"] as { url: string }).url)).port) });
      far.script("SendMessage", DONE);
      await a2a.send(sid, "main");
      assert.equal((await end(sid))[1], "merged");
      assert.deepEqual([(threads(far).at(-1) as unknown[])[1], isAsking(place, sid)], ["task-1", ["", false]]);
    }
  });

  test("is over once the agent may have the answer", async (t) => {
    for (const [reply, poll, reason] of [
      [new Raw(), WORKING, /^FAIL no answer: /], [new Raw(500), WORKING, /^FAIL HTTP 500$/], [WORKING, new Raw(401), /^FAIL auth rejected/], [new Fault(-32001, "Task not found", 404), WORKING, /^FAIL Task not found/],
      [new Raw(200, "x"), WORKING, /^FAIL invalid answer/],
    ] as const) {
      const place = await asked(t);
      place.far.script("SendMessage", reply, DONE).script("GetTask", poll);
      await place.a2a.send(place.sid, "main");
      const [activity, result, log] = await place.end(place.sid);
      assert.deepEqual([activity, log, isAsking(place, place.sid)], ["failed", "", ["", false]]);
      assert.match(String(result), reason);
      await place.a2a.send(place.sid, "again");
      await place.end(place.sid);
      assert.equal((threads(place.far).at(-1) as unknown[])[1], undefined);
    }
  });

  test("stays open if the time is up before the answer has gone out, and nothing is canceled", async (t) => {
    // The clock jumps as soon as the message wants to go out, as if nobody had taken the connection for so long.
    let [gone, jump] = [0, 0];
    const after: Clock["after"] = (ms, call) => {
      gone += jump;
      return systemClock.after(ms, call);
    };
    const place = await asked(t, { clock: { now: () => systemClock.now() + gone, date: () => systemClock.date(), after }, target: { timeout: 1 } });
    place.far.close();
    jump = 2000;
    await place.a2a.send(place.sid, "main");
    assert.deepEqual(await place.end(place.sid), ["failed", "FAIL timeout after 1s", "Which branch?"]);
    assert.deepEqual([isAsking(place, place.sid), place.far.calls("CancelTask")], [["input-required", true], []]);
  });

  test("is withdrawn by a stop or an archive, once, and the log says if that is not sure", async (t) => {
    for (const how of ["stop", "archive"] as const) {
      for (const [reply, isSure] of [[task("canceled"), true], [new Fault(-32002), false], [new Raw(503), false], [holds, false]] as const) {
        const place = await asked(t, reply === holds ? { pace: { cancelMs: 200 } } : {});
        const { far, a2a, store, parts, end, entry, sid } = place;
        far.script("CancelTask", reply);
        const ending = (): Promise<Answer> => (how === "stop" ? a2a.stop(sid) : archive({ store, queue: parts.queue, acp: nobody, cli: nobody, a2a }, sid));
        assert.deepEqual([await ending(), await ending()], [FINE, FINE]);
        assert.deepEqual(far.calls("CancelTask"), [{ id: "task-1" }]);
        assert.deepEqual([await end(sid), isAsking(place, sid)], [["done", null, isSure ? "Which branch?" : `Which branch?\n${NOT_SURE}\n`], ["", false]]);
        assert.deepEqual([entry(sid)["expired"], entry(sid)["archived"]], [true, how === "archive" ? true : undefined]);
        assert.deepEqual(await a2a.send(sid, "main"), EXPIRED);
      }
    }
  });

  test("leaves no log behind if the clean-up removes the session meanwhile", async (t) => {
    const { far, a2a, store, sid, log } = await asked(t);
    far.script("CancelTask", async () => {
      store.remove(new Set([sid]));
      fs.rmSync(log(`${sid}.md`));
      return new Fault(-32002);
    });
    assert.deepEqual(await a2a.stop(sid), FINE);
    assert.deepEqual([far.calls("CancelTask").length, fs.existsSync(log(`${sid}.md`))], [1, false]);
  });

  test("that somebody has answered is canceled at once: which task it is, is known", async (t) => {
    const { far, a2a, end, sid } = await asked(t, { pace: { settleMs: 100_000 } });
    far.script("SendMessage", holds).script("CancelTask", task("canceled"));
    await a2a.send(sid, "main");
    await until("it has the answer", () => far.messages().length === 2);
    await a2a.stop(sid);
    assert.deepEqual([await end(sid), far.calls("CancelTask")], [["done", "FAIL stopped", ""], [{ id: "task-1" }]]);
  });

  test("cannot be withdrawn if nobody knows the agent any more, or its token", async (t) => {
    for (const config of [[], [{ name: "far", url: "http://127.0.0.1:1/" }], null]) {
      const { far, a2a, targets, end, sid } = await asked(t);
      targets(...(config ?? [[far, { token_env: "NONE" }]]));
      await a2a.stop(sid);
      assert.deepEqual([(await end(sid))[2], far.calls("CancelTask")], [`Which branch?\n${NOT_SURE}\n`, []]);
    }
  });

  test("is withdrawn also if somebody wants to answer it at that moment", async (t) => {
    const { far, a2a, sid } = await asked(t);
    far.script("CancelTask", task("canceled")).script("SendMessage", WORKING).script("GetTask", WORKING);
    const [sent] = await Promise.all([a2a.send(sid, "main"), a2a.stop(sid)]);
    assert.ok([200, 410].includes(sent.status), String(sent.status));
    assert.deepEqual([a2a.runs(sid), far.calls("CancelTask")], [false, [{ id: "task-1" }]]);
    assert.deepEqual(await a2a.send(sid, "main"), EXPIRED);
  });
});

describe("a stop", () => {
  test("cancels the task, keeps what was said, and ends the conversation", async (t) => {
    for (const version of ["1.0", "0.3"]) {
      const { far, a2a, start, end, entry, logOf } = await begun(t, { version });
      const { old } = far;
      far.script("SendMessage", task("working", { old })).script("GetTask", task("working", { outputs: ["half"], old })).script("CancelTask", task("canceled", { old }));
      const sid = await start();
      await until("it has said something", () => logOf(sid) === "half");
      assert.deepEqual(await a2a.stop(sid), FINE);
      assert.deepEqual(await end(sid), ["done", "FAIL stopped", "half"]);
      assert.deepEqual([entry(sid)["expired"], entry(sid)["preview"]], [true, "hello"]);
      assert.deepEqual(far.calls(old ? "tasks/cancel" : "CancelTask"), [{ id: "task-1" }]);
      assert.deepEqual(await a2a.send(sid, "x"), EXPIRED);
    }
  });

  test("says so if the agent may still work", async (t) => {
    for (const reply of [new Fault(-32002), new Raw(), WORKING, holds]) {
      const { far, a2a, start, end, logOf } = await begun(t, { pace: { cancelMs: 200 } });
      far.script("SendMessage", WORKING).script("GetTask", task("working", { outputs: ["half\n\n"] })).script("CancelTask", reply);
      const sid = await start();
      await until("it has said something", () => logOf(sid) !== "");
      await Promise.all([a2a.stop(sid), a2a.stop(sid)]);
      assert.deepEqual(await end(sid), ["done", "FAIL stopped", `half\n${NOT_SURE}\n`]);
      assert.equal(far.calls("CancelTask").length, 1);
    }
  });

  test("says so also below a log that is full", async (t) => {
    const { far, a2a, start, end } = await begun(t);
    far.script("SendMessage", task("working", { outputs: ["x".repeat(2_100_000)] })).script("GetTask", holds).script("CancelTask", new Fault(-32002));
    const sid = await start();
    await until("its task is asked for", () => far.calls("GetTask").length > 0);
    await a2a.stop(sid);
    const [, , log] = await end(sid);
    assert.ok(log.endsWith(`x\n[truncated at 2MB]\n${NOT_SURE}\n`), log.slice(-200));
  });

  test("waits a moment for an answer that is on its way, for it may say what to cancel", async (t) => {
    for (const [answer, canceled, log] of [[WORKING, [{ id: "task-1" }], ""], [task("completed", { outputs: ["RESULT: x"] }), [], "RESULT: x"]] as const) {
      const { far, a2a, start, end } = await begun(t, { pace: { settleMs: 20_000 } });
      const { promise, resolve } = gate();
      far.script("CancelTask", task("canceled")).script("GetTask", WORKING).script("SendMessage", async () => {
        await promise;
        return answer;
      });
      const sid = await start();
      await until("it has the message", () => far.messages().length === 1);
      const stopped = a2a.stop(sid);
      resolve();
      assert.deepEqual(await stopped, FINE);
      assert.deepEqual([await end(sid), far.calls("CancelTask")], [["done", "FAIL stopped", log], canceled]);
    }
  });

  test("looks for the task of an agent that holds the message, and hangs up", async (t) => {
    const { far, a2a, start, end } = await begun(t);
    far.script("SendMessage", holds).script("CancelTask", task("canceled")).script("ListTasks", async ({ contextId }) => ({ tasks: [task("working", { id: "mine", contextId })] }));
    const sid = await start();
    await until("it has the message", () => far.messages().length === 1);
    await a2a.stop(sid);
    assert.deepEqual([await end(sid), far.calls("CancelTask")], [["done", "FAIL stopped", ""], [{ id: "mine" }]]);
    await until("no connection is left", () => far.open === 0);
    far.script("ListTasks", new Fault(-32601));
    const other = await start();
    await until("it has the message", () => far.messages().length === 2);
    await a2a.stop(other);
    assert.deepEqual(await end(other), ["done", "FAIL stopped", `${NOT_SURE}\n`]);
  });

  test("believes the agent if the task ends while it is canceled", async (t) => {
    const { far, a2a, start, end } = await begun(t);
    far.script("SendMessage", WORKING).script("GetTask", WORKING).script("CancelTask", async () => {
      far.script("GetTask", task("completed", { outputs: ["RESULT: x"] }));
      const before = far.calls("GetTask").length;
      await until("the end is known", () => far.calls("GetTask").length > before);
      await new Promise((resolve) => setTimeout(resolve, 50));
      return new Fault(-32002, "Task is over");
    });
    const sid = await start();
    await until("it is asked for", () => far.calls("GetTask").length > 0);
    await a2a.stop(sid);
    assert.deepEqual(await end(sid), ["done", "FAIL stopped", "RESULT: x"]);
  });

  test("of a question that comes at that very moment cancels it, once", async (t) => {
    const { far, a2a, start, end, entry } = await begun(t, { pace: { settleMs: 20_000 } });
    const { promise, resolve } = gate();
    far.script("CancelTask", task("canceled")).script("SendMessage", async () => {
      await promise;
      return task("input-required", { note: "Which?" });
    });
    const sid = await start();
    await until("it has the message", () => far.messages().length === 1);
    const stopped = a2a.stop(sid);
    resolve();
    await stopped;
    assert.deepEqual([await end(sid), far.calls("CancelTask")], [["done", "FAIL stopped", "Which?"], [{ id: "task-1" }]]);
    assert.deepEqual([entry(sid)["attention"], (entry(sid)["remote"] as { open: boolean }).open], ["", false]);
  });

  test("before the message has gone out: it never does", async (t) => {
    const disk = new HandDisk();
    const { far, a2a, start, store, entry } = await begun(t, { disk: disk.write });
    const started = start();
    await until("it is being written", () => disk.isBusy);
    const [sid = ""] = store.sids(); // Somebody has seen it in the list.
    const stopped = a2a.stop(sid);
    await turn();
    await disk.end();
    assert.equal(await started, sid);
    await until("its end is being written", () => disk.isBusy);
    await disk.end();
    await until("it is settled", () => disk.isBusy);
    await disk.end();
    assert.deepEqual(await stopped, FINE);
    assert.deepEqual([entry(sid)["activity"], entry(sid)["result"], entry(sid)["expired"], far.calls()], ["done", "FAIL stopped", true, []]);
  });

  test("goes on to look for the task if the message fails meanwhile", async (t) => {
    for (const isKnown of [true, false]) {
      const { far, a2a, start, end } = await begun(t, { pace: { settleMs: 200 } });
      const { promise, resolve } = gate();
      far.script("CancelTask", task("canceled")).script("SendMessage", async () => {
        await promise;
        return new Raw();
      });
      far.script("ListTasks", async ({ contextId }) => ({ tasks: isKnown ? [task("working", { contextId })] : [] }));
      const sid = await start();
      await until("it has the message", () => far.messages().length === 1);
      const stopped = a2a.stop(sid);
      resolve();
      await stopped;
      assert.deepEqual([await end(sid), far.calls("CancelTask").length], [["done", "FAIL stopped", isKnown ? "" : `${NOT_SURE}\n`], isKnown ? 1 : 0]);
    }
  });

  test("ends also the turn of a message that was faster", async (t) => {
    const { far, a2a, start, end, entry, parts, store } = await begun(t);
    const sid = await start();
    await end(sid);
    far.script("SendMessage", WORKING).script("GetTask", WORKING).script("CancelTask", task("canceled"));
    const run = parts.queue.run.bind(parts.queue);
    let sent: Answer | null = null;
    t.mock.method(parts.queue, "run", async (name: string, work: () => Promise<unknown>) => {
      if (sent === null) {
        sent = FINE; // Its own call goes through.
        sent = await a2a.send(sid, "more");
      }
      return run(name, work);
    });
    const seen: unknown[] = [];
    store.on(({ why, after }) => void (why === "stop" && seen.push(after?.get("activity"))));
    assert.deepEqual(await a2a.stop(sid), FINE);
    assert.equal(sent?.["status"], 200);
    assert.deepEqual([seen, (await end(sid)).slice(0, 2), entry(sid)["expired"], a2a.runs(sid)], [["processing"], ["done", "FAIL stopped"], true, false]);
    assert.equal(far.calls("CancelTask").length, 1);
  });

  test("of a session that the disk then refuses finds none", async (t) => {
    const disk = new HandDisk();
    const { a2a, store, parts } = await begun(t, { disk: disk.write });
    const started = a2a.start({ name: "far", text: "x", run: null });
    await until("it is being written", () => disk.isBusy);
    const [sid = ""] = store.sids();
    const archived = archive({ store, queue: parts.queue, acp: nobody, cli: nobody, a2a }, sid);
    await turn();
    await disk.end(full());
    assert.equal((await started).status, 502);
    const saved = store.saved(); // The disk has room again.
    await disk.end();
    await saved;
    assert.deepEqual(await archived, refused(404, "sid not found"));
    assert.deepEqual([store.sids(), a2a.runs(sid)], [[], false]);
  });

  test("comes before the second try of a message that the agent has refused", async (t) => {
    const { far, a2a, start, end } = await begun(t, { pace: { settleMs: 100 } });
    const { promise, resolve } = gate();
    far.script("SendMessage", async () => {
      await promise;
      return new Fault(-32602, "unknown context");
    });
    const sid = await start();
    await until("it has the message", () => far.messages().length === 1);
    const stopped = a2a.stop(sid);
    resolve();
    await stopped;
    assert.deepEqual([(await end(sid)).slice(0, 2), far.messages().length], [["done", "FAIL stopped"], 1]);
  });

  test("ends the turn also if we make a mistake while we cancel the task", async (t) => {
    const { far, a2a, start, end, told } = await begun(t);
    t.mock.method(A2aAgent.prototype, "cancel", () => Promise.reject(new TypeError("a mistake")));
    far.script("SendMessage", WORKING).script("GetTask", WORKING);
    const sid = await start();
    assert.deepEqual(await a2a.stop(sid), FINE);
    assert.deepEqual([await end(sid), a2a.runs(sid)], [["done", "FAIL stopped", `${NOT_SURE}\n`], false]);
    assert.match(told.join("\n"), /TypeError: a mistake/);
  });

  test("of a session without a turn only ends it", async (t) => {
    const { far, a2a, start, end, ends, store, parts, entry } = await begun(t);
    const sid = await start();
    await end(sid);
    await a2a.stop(sid);
    assert.deepEqual([await end(sid), entry(sid)["expired"]], [["done", "done", "RESULT: done"], true]);
    await ends(far, new Raw(500));
    const [failed = ""] = store.sids().slice(-1);
    assert.deepEqual(await archive({ store, queue: parts.queue, acp: nobody, cli: nobody, a2a }, failed), FINE);
    assert.deepEqual([(await end(failed)).slice(0, 2), entry(failed)["archived"]], [["failed", "FAIL HTTP 500"], true]);
    assert.deepEqual([far.calls("CancelTask"), rowsOf(store).map(({ sid: one }) => one)], [[], [sid]]);
  });
});

describe("the end of paihuo", () => {
  test("ends all turns side by side, and gives nobody a place any more", async (t) => {
    const { far, a2a, parts, start, end, entry } = await begun(t);
    const idle = await start();
    await end(idle);
    let asked = 0;
    far.script("SendMessage", WORKING).script("GetTask", WORKING).script("CancelTask", async () => {
      asked += 1;
      await until("all of them are asked", () => asked === 3); // One after the other they would never be.
      return task("canceled");
    });
    const sids = await Promise.all([start(), start(), start()]);
    // Without its id nobody can cancel a task, and the first two would wait for the third in vain.
    await until("each has its task", () => sids.every((sid) => (entry(sid)["remote"] as { task: string }).task !== ""));
    await endAllIn(parts.remotes, "paihuo stopped");
    for (const sid of sids) assert.deepEqual(await end(sid), ["failed", "FAIL paihuo stopped", ""]);
    assert.equal((await end(idle))[0], "waiting_for_input");
    const none = refused(503, "paihuo is stopping");
    assert.deepEqual([await a2a.start({ name: "far", text: "x", run: null }), await a2a.send(idle, "x")], [none, none]);
  });

  test("cuts off a start, and leaves nothing of it", async (t) => {
    const { far, a2a, parts, store, folder } = await begun(t, { pace: { discoverMs: 100_000 } });
    far.cards.set("/.well-known/agent-card.json", holds);
    const started = a2a.start({ name: "far", text: "x", run: null });
    await until("it reads the card", () => far.heard.length === 1);
    await endAllIn(parts.remotes, "paihuo stopped");
    assert.deepEqual(await started, refused(503, "paihuo is stopping"));
    assert.deepEqual([store.sids(), fs.readdirSync(join(folder, "logs")), parts.remotes.all()], [[], [], []]);
    await until("no connection is left", () => far.open === 0);
  });

  test("comes before a start has asked anybody", async (t) => {
    const { far, a2a, parts } = await begun(t);
    const { targets, remotes } = parts;
    const find = targets.a2aTarget.bind(targets);
    t.mock.method(targets, "a2aTarget", async (name: string) => {
      if (remotes.all().length > 0) void endAllIn(remotes, "paihuo stopped");
      return find(name);
    });
    assert.deepEqual(await a2a.start({ name: "far", text: "x", run: null }), refused(503, "paihuo is stopping"));
    assert.deepEqual(far.heard, []);
  });
});

test("a token is nowhere but in the requests to its agent", async (t) => {
  const TOKEN = 'tok-3f"9a\\51c0';
  const echo = `your token was ${TOKEN}`;
  const { far, ends, folder, told, a2a, store, end } = await begun(t, { environment: { TOKEN }, target: { token_env: "TOKEN" } });
  for (const answer of [
    new Fault(-32603, echo), task("failed", { note: echo }), task("completed", { outputs: [`${echo}\nRESULT: ${echo}`] }), message(echo), task("input-required", { note: echo }),
    task("completed", { outputs: [[{ data: { seen: echo } }]] }), task("completed", { outputs: [[{ text: "it is " }, { text: TOKEN.slice(0, 4) }, { text: TOKEN.slice(4) }]] }), new Raw(500, echo),
  ]) await ends(far, answer);
  const [sid = ""] = store.sids().slice(-1);
  far.script("SendMessage", task("rejected", { note: echo }));
  await a2a.send(sid, "again");
  assert.deepEqual((await end(sid))[1], "FAIL rejected: your token was [token]");
  const wanted = [TOKEN, JSON.stringify(TOKEN).slice(1, -1), JSON.stringify(JSON.stringify(TOKEN).slice(1, -1)).slice(1, -1)];
  const texts = [JSON.stringify(rowsOf(store)), told.join("\n"), ...["registry.json", ...fs.readdirSync(join(folder, "logs")).map((name) => `logs/${name}`)].map((name) => fs.readFileSync(join(folder, name), "utf8"))];
  for (const text of texts) for (const token of wanted) assert.ok(!text.includes(token), text.slice(0, 300));
  assert.ok(texts.join().includes("[token]"));
  assert.deepEqual([...new Set(far.heard.map(({ headers }) => headers.authorization))], [`Bearer ${TOKEN}`]);
});

test("a short token does no harm to the words of the protocol", async (t) => {
  const { far, a2a, start, end } = await begun(t, { environment: { TOKEN: "4" }, target: { token_env: "TOKEN" } });
  const ids = { id: "task-4", contextId: "context-4" };
  far.script("SendMessage", task("working", ids)).script("GetTask", task("completed", { ...ids, outputs: ["RESULT: ok 4"] }));
  const sid = await start();
  assert.deepEqual(await end(sid), ["waiting_for_input", "ok [token]", "RESULT: ok [token]"]);
  await a2a.send(sid, "more");
  await end(sid);
  assert.deepEqual([far.calls("GetTask")[0]?.["id"], threads(far).at(-1)], ["task-4", ["context-4", undefined]]);
});
