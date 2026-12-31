/** The sessions with acp: targets. What an agent may say is in acp-agent.test.ts, and how an old conversation goes on in acp-reopen.test.ts. */

import assert from "node:assert/strict";
import { chmodSync, existsSync, mkdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";

import { Acp } from "../src/core/acp.ts";
import { archive } from "../src/core/archive.ts";
import type { Answer } from "../src/core/answer.ts";
import { Logs } from "../src/core/logs.ts";
import { endAllIn } from "../src/core/places.ts";
import { HandClock } from "../src/os/clock.ts";
import { replaceFile } from "../src/os/files.ts";
import { Float } from "../src/os/json.ts";
import type { JsonValue } from "../src/os/json.ts";
import type { AgentCommand, Agents } from "../src/os/process.ts";
import { HANGS, acpRunner, acpVectors, passing } from "./acp-help.ts";
import type { AcpRunner } from "./acp-help.ts";
import { nobody, plain } from "./cli-help.ts";
import { until } from "./help.ts";
import { HandDisk, full, turn } from "./store-help.ts";

const root = process.getuid?.() === 0;
const { limits } = acpVectors;
const FINE = { exit_code: 0, stdout: "", stderr: "" };
const GONE: Answer = { status: 410, body: { error: "acp session expired" } };
const BUSY: Answer = { status: 409, body: { error: "acp turn in progress" } };
const FULL: Answer = { status: 429, body: { error: "acp concurrency limit" } };
/** Every turn has its number for a conclusion. */
const COUNTS = 'open; t=0; while :; do t=$((t+1)); say "RESULT: turn $t"; over; hear; done';
/** Begins with something that takes long, and says so. */
const TOOL = 'update \'"tool_call", "toolCallId": "t"\'; say "on it\\\\n"';
/** Like HANGS, but it does not even care for that. */
const DEAF = 'open; say "on it\\\\n"; nap';

function seconds(value: JsonValue | undefined): number {
  assert.ok(value instanceof Float, String(value));
  return value.value;
}

function alive(pid: number): boolean {
  try {
    return process.kill(pid, 0);
  } catch {
    return false;
  }
}

const task = (name: string, text = "x") => ({ kind: "acp", name, text, run: null, folder: null, model: null, effort: null });
const isUp = (place: AcpRunner, sid: string): Promise<void> => {
  return until("it is on it", () => existsSync(place.log(`${sid}.md`)) && place.said(sid).includes("on it"));
};

describe("a task", () => {
  test("is on the disk before the agent hears of it, and so is its end before anybody is told", async (t) => {
    // The agent looks into registry.json itself, and says what it was told.
    const place = await acpRunner(t, { looks: 'open; grep -E "activity" ../registry.json >&2; echo "$line" >&2; say "I look\\\\nRESULT: fine"; over; nap' });
    const { status, body } = await place.ask("looks", "派活 $HOME", { run: "r" });
    const sid = String(body["sid"]);
    assert.match(sid, /^acp-[0-9a-f]{8}-[0-9a-f-]{27}$/);
    assert.deepEqual([status, body], [200, { ...FINE, stdout: `{"sid": "${sid}"}`, sid, run: "r" }]);
    const entry = await place.over(sid);
    assert.deepEqual(entry, {
      ...{ target: "acp:looks", run: "r", at: entry["at"], kind: "acp", folder: join(place.folder, "workspace") },
      ...{ activity: "waiting_for_input", result: "fine", preview: "I look\nRESULT: fine", expired: false, permission: "work" },
      ...{ duration_sec: entry["duration_sec"], process_exit_code: null, settled: true, files: [] },
    });
    const prompt = { sessionId: "s", prompt: [{ type: "text", text: "派活 $HOME" }] };
    const [activity, line] = readFileSync(place.log(`${sid}.stderr.log`), "utf8").trimEnd().split("\n");
    assert.match(activity ?? "", /"processing"/);
    assert.deepEqual(JSON.parse(line ?? ""), { jsonrpc: "2.0", id: 3, method: "session/prompt", params: prompt });
    await until("its end is on the disk", () => place.readRegistry().includes('"activity": "waiting_for_input"'));
    assert.deepEqual([place.said(sid), place.store.run("r")], ["I look\nRESULT: fine", [sid]]);
    for (const name of [`${sid}.md`, `${sid}.stderr.log`]) assert.equal(statSync(place.log(name)).mode & 0o777, 0o600);
  });

  test("a refusal starts nothing", async (t) => {
    const place = await acpRunner(t, { counts: COUNTS });
    const ask = (name: string, folder: string | null) => place.acp.start({ ...task(name), folder });
    assert.deepEqual(await ask("none", null), { status: 400, body: { error: "unknown acp target" } });
    assert.equal((await ask("counts", "relative")).status, 400);
    assert.equal((await ask("counts", place.folder)).status, 403);
    assert.deepEqual([place.store.sids(), place.parts.places.all()], [[], []]);
  });

  test("an agent that does not begin says why, and leaves neither a session nor a place", async (t) => {
    const place = await acpRunner(t, {
      crash: 'echo "no credentials" >&2; exit 3',
      newer: 'hear; result \'{"protocolVersion": 2}\'; nap',
      login: 'hear; result \'{"authMethods": [{"name": "Log in", "id": "x"}]}\'; hear; error -32000 "Authentication required"; nap',
      nameless: "hello; hear; result '{}'; nap",
    }, { most: 1 });
    for (const [name, words] of [
      ["crash", "acp process exited (exit code 3)\nno credentials"], ["newer", "agent wants ACP protocol version 2, not 1"],
      ["login", "acp error -32000: Authentication required\nLog in: x"], ["nameless", "session/new missing sessionId"],
    ] as const) {
      const body = { error: "acp start failed", stderr: words, exit_code: 1, stdout: "" };
      assert.deepEqual(await place.acp.start(task(name)), { status: 502, body });
      assert.deepEqual([place.parts.places.all(), place.store.sids()], [[], []]);
    }
  });

  test("an agent that does not answer has thirty seconds for each of the first two steps", async (t) => {
    const clock = new HandClock();
    const place = await acpRunner(t, { mute: "nap", slow: "hello; nap" }, { clock });
    for (const [name, method] of [["mute", "initialize"], ["slow", "session/new"]] as const) {
      let isOver = false;
      const asked = place.acp.start(task(name)).finally(() => (isOver = true));
      await passing(clock, new Promise((resolve) => setTimeout(resolve, 300))); // It has begun by then, or its time only gets longer.
      await clock.advance((limits.ACP_INIT_TIMEOUT_SEC - 5) * 1000);
      assert.equal(isOver, false);
      await clock.advance(6000);
      const { status, body } = await passing(clock, asked);
      assert.deepEqual([status, body["stderr"]], [502, `${method} timed out`]);
    }
  });

  test("a disk that is full stops it, and the agent ends", async (t) => {
    let isFull = false;
    const disk = async (path: string, text: string): Promise<void> => {
      if (isFull) throw full();
      await replaceFile(path, text);
    };
    const place = await acpRunner(t, { counts: COUNTS }, { disk, most: 1 });
    const sid = await place.start("counts");
    const before = JSON.stringify(await place.over(sid));
    isFull = true;
    await assert.rejects(place.acp.send(sid, "x"), { code: "ENOSPC" }); // The ingress makes a 500 of it.
    assert.deepEqual([JSON.stringify(await place.over(sid)), place.said(sid)], [before, "RESULT: turn 1"]);
    await place.acp.stop(sid);
    const { status, body } = await place.acp.start(task("counts"));
    assert.deepEqual([status, body["error"]], [502, "acp start failed"]);
    assert.match(String(body["stderr"]), /^\[Errno 28\]/);
    assert.deepEqual([place.parts.places.all(), place.store.sids()], [[], [sid]]);
    isFull = false;
    await place.start("counts");
  });
});

describe("a turn", () => {
  test("begins when the last one is over, in the same process, and has nothing of it", async (t) => {
    const place = await acpRunner(t, { counts: COUNTS, once: 'open; say "RESULT: one"; over; hear; over; nap' });
    const [sid, other] = [await place.start("counts"), await place.start("once")];
    await Promise.all([place.over(sid), place.over(other)]);
    for (const n of [2, 3]) {
      assert.deepEqual(await place.acp.send(sid, "x"), { status: 200, body: { ...FINE, sid } });
      const { result, activity, preview } = await place.over(sid);
      assert.deepEqual([result, activity, preview, place.said(sid)], [`turn ${n}`, "waiting_for_input", `RESULT: turn ${n}`, `RESULT: turn ${n}`]);
    }
    await place.acp.send(other, "x");
    const { result, preview } = await place.over(other);
    assert.deepEqual([result, preview, place.said(other)], [null, "", ""]);
  });

  test("may end in many ways, and only the end of the agent ends the session", async (t) => {
    const place = await acpRunner(t, {
      error: 'open; say "RESULT: good\\\\n"; error -32603 "rate\\\\n limited"; hear; say "RESULT: later"; over; nap',
      refuses: "open; over refusal; nap",
      cancels: 'open; say "RESULT: x"; over cancelled; hear; over; nap',
      odd: "open; result 5; nap",
      crash: 'open; say "RESULT: good\\\\n"; echo "it  broke" >&2; exit 5',
      long: `open; error 1 ${"x".repeat(7000)}; nap`,
    }, { most: 6 });
    const states = async (name: string) => {
      const sid = await place.start(name);
      const { activity, result, expired, process_exit_code: exit } = await place.over(sid);
      return { sid, state: [activity, result, expired, exit, place.acp.runs(sid)] };
    };
    const { sid, state } = await states("error");
    assert.deepEqual(state, ["failed", "FAIL acp error -32603: rate\n limited", false, null, true]);
    assert.equal((await place.acp.send(sid, "x")).status, 200);
    assert.equal((await place.over(sid))["result"], "later");
    assert.deepEqual((await states("refuses")).state, ["waiting_for_input", "FAIL refusal", false, null, true]);
    const cancelled = await states("cancels");
    assert.deepEqual(cancelled.state, ["done", "x", false, null, true]);
    assert.equal((await place.acp.send(cancelled.sid, "x")).status, 200);
    assert.deepEqual((await states("odd")).state, ["waiting_for_input", null, false, null, true]);
    const crashed = await states("crash");
    assert.deepEqual(crashed.state, ["failed", "FAIL acp process exited (exit code 5) it broke", true, 5, false]);
    assert.deepEqual(await place.acp.send(crashed.sid, "x"), GONE);
    assert.equal((await states("long")).state[1]?.toString().length, 5 + 6000);
  });

  test("is over with the answer to its prompt, also if the agent goes on at once", async (t) => {
    const place = await acpRunner(t, { talks: "open; cat ../talks; nap", fails: "open; cat ../fails; nap" });
    const words = (text: string) => ({ method: "session/update", params: { update: { sessionUpdate: "agent_message_chunk", content: { type: "text", text } } } });
    for (const [name, answer] of [["talks", { result: {} }], ["fails", { error: { code: 1 } }]] as const) {
      // All of it in one piece, so nobody has a moment to look in between.
      const lines = [words("RESULT: one\n"), { id: 3, ...answer }, words("RESULT: late\n")];
      writeFileSync(join(place.folder, name), lines.map((line) => `${JSON.stringify(line)}\n`).join(""));
    }
    for (const [name, wanted] of [["talks", "one"], ["fails", "FAIL acp error 1: None"]] as const) {
      const sid = await place.start(name);
      const { result, preview } = await place.over(sid);
      assert.deepEqual([result, name === "talks" ? preview : ""], [wanted, name === "talks" ? "RESULT: one\n" : ""]);
      // Between two messages paihuo may let others go first, so the late words may come a moment later.
      await until("the late words", () => place.said(sid) === "RESULT: one\nRESULT: late\n");
      assert.equal(place.field(sid, "result"), wanted);
    }
  });

  test("fails if its last words cannot be written, also if the answer to its prompt comes in one piece with them", async (t) => {
    const words = { method: "session/update", params: { update: { sessionUpdate: "agent_message_chunk", content: { type: "text", text: "RESULT: found it\n" } } } };
    const place = await acpRunner(t, { talks: "open; while [ ! -e ../go ]; do sleep 0.02; done; cat ../talks; nap" });
    writeFileSync(join(place.folder, "talks"), [words, { id: 3, result: {} }].map((line) => `${JSON.stringify(line)}\n`).join(""));
    const sid = await place.start("talks");
    mkdirSync(place.log(`${sid}.md`)); // Nobody can write into a folder, as little as onto a full disk.
    writeFileSync(join(place.folder, "go"), "");
    const { activity, result, expired } = await place.over(sid);
    assert.deepEqual([activity, expired], ["failed", true]);
    assert.match(String(result), /^FAIL acp reader failed: \[Errno 21\] /);
  });

  test("ends with a mistake of ours, also for an A2A client, and stderr says where that is", async (t) => {
    class SlippingLogs extends Logs {
      override size(): never {
        throw new TypeError("a slip"); // It is asked for at the end of the turn of such a client.
      }
    }
    const place = await acpRunner(t, { counts: COUNTS }, { logs: (folder) => new SlippingLogs(folder) });
    const { body } = await place.acp.start({ ...task("counts"), inbound: { context: "c", note: null } });
    const { activity, result, expired, inbound = null } = await place.left(String(body["sid"]));
    assert.deepEqual([activity, result, expired], ["failed", "FAIL internal error", true]);
    const { turns } = plain(inbound) as { turns: { state: string; result: string }[] };
    assert.deepEqual(turns.map((one) => [one.state, one.result]), [["failed", "FAIL internal error"]]);
    assert.match(place.told.join("\n"), /^TypeError: a slip\n +at .*acp\.test\.ts/);
  });

  test("does not begin if the log of the last one has to stay, and the session goes on later", { skip: root }, async (t) => {
    const place = await acpRunner(t, { counts: COUNTS });
    const sid = await place.start("counts");
    const before = JSON.stringify(await place.over(sid));
    chmodSync(place.log(`${sid}.md`), 0o400);
    await assert.rejects(place.acp.send(sid, "x"), { code: "EACCES" }); // The ingress makes a 500 of it, as paihuo.py does.
    assert.deepEqual([JSON.stringify(await place.over(sid)), place.said(sid)], [before, "RESULT: turn 1"]);
    chmodSync(place.log(`${sid}.md`), 0o600);
    await place.acp.send(sid, "x");
    assert.deepEqual([(await place.over(sid))["result"], place.said(sid)], ["turn 2", "RESULT: turn 2"]);
  });

  test("late words of the last turn change nothing, and none gets into the next", async (t) => {
    const place = await acpRunner(t, { late: 'open; say "RESULT: one\\\\n"; over; sleep 0.1; say "RESULT: late"; hear; say "two"; over; nap' });
    const sid = await place.start("late");
    assert.equal((await place.over(sid))["result"], "one");
    await until("the late words are there", () => place.said(sid).includes("late"));
    assert.equal(place.field(sid, "result"), "one");
    await place.acp.send(sid, "x");
    assert.deepEqual([(await place.over(sid))["result"], place.said(sid)], [null, "two"]);
  });

  test("the permission of the target decides, but not the agent", async (t) => {
    const script = `open; mine=$id; send '{"id": "q", "method": "session/request_permission", "params": {"options": [{"kind": "reject_once", "optionId": "no"}, {"kind": "allow_always", "optionId": "yes"}]}}'
      hear; case $line in *yes*) say "RESULT: yes";; *no*) say "RESULT: no";; esac; id=$mine; over; nap`;
    const place = await acpRunner(t, { works: script, reads: { script, permission: "readonly" } });
    const [works, reads] = [await place.start("works"), await place.start("reads")];
    assert.deepEqual([(await place.over(works))["result"], (await place.over(reads))["result"]], ["yes", "no"]);
    assert.equal(place.field(reads, "permission"), "readonly");
  });

  test("of several messages at once only one wins", async (t) => {
    const place = await acpRunner(t, { counts: `open; over; hear; sleep 0.2; say "RESULT: two"; over; nap` });
    const sid = await place.start("counts");
    await place.over(sid);
    const answers = await Promise.all(Array.from({ length: 5 }, () => place.acp.send(sid, "x")));
    assert.deepEqual(answers.map(({ status }) => status).toSorted(), [200, 409, 409, 409, 409]);
    assert.deepEqual(answers.find(({ status }) => status === 409), BUSY);
    assert.equal((await place.over(sid))["result"], "two");
  });
});

describe("the limits of a turn", () => {
  test("its time, whatever the agent does", async (t) => {
    const clock = new HandClock();
    const place = await acpRunner(t, { runs: { script: `open; ${TOOL}; nap`, timeout: 300 } }, { clock, speed: 5 });
    const sid = await place.start("runs");
    await isUp(place, sid);
    await clock.advance(299_000);
    assert.equal(place.field(sid, "activity"), "processing");
    await clock.advance(1000);
    const { activity, result, duration_sec: spent, process_exit_code: exit } = await place.over(sid);
    assert.deepEqual([activity, result, exit], ["failed", "FAIL acp turn hard timeout after 300s", null]);
    assert.ok(seconds(spent) >= 300 && seconds(spent) < 303, String(seconds(spent))); // Not what comes after it.
    assert.equal(place.acp.runs(sid), false);
  });

  test("two minutes without a word, but not while a tool runs", async (t) => {
    const clock = new HandClock();
    const tool = (rest: string): string => `update '"tool_call${rest}, "toolCallId": "t"'`;
    const place = await acpRunner(t, {
      silent: `open; echo x; while [ ! -e ../go ]; do sleep 0.02; done; echo y; nap`,
      builds: `open; ${tool('", "status": "pending"')}; say x; while [ ! -e ../go ]; do sleep 0.02; done; ${tool('_update", "status": "completed"')}; nap`,
    }, { clock, speed: 5 });
    const [silent, builds] = [await place.start("silent"), await place.start("builds")];
    const sessions = place.parts.places.all();
    const almost = limits.ACP_TURN_SILENCE_SEC * 1000 - 1000;
    await until("the tool runs", () => existsSync(place.log(`${builds}.md`)));
    await clock.advance(almost);
    writeFileSync(join(place.folder, "go"), "");
    await until("both have said something more", () => sessions.every(({ heardAt }) => heardAt >= almost));
    await clock.advance(almost);
    assert.deepEqual([place.field(silent, "activity"), place.field(builds, "activity")], ["processing", "processing"]);
    await clock.advance(1000);
    for (const sid of [silent, builds]) {
      const { activity, result, expired, duration_sec: spent } = await place.over(sid);
      assert.deepEqual([activity, result, expired], ["failed", "FAIL acp turn silence timeout", true]);
      assert.ok(seconds(spent) * 1000 > 2 * almost, String(seconds(spent))); // Not when the first two minutes were over.
    }
  });

  test("a tool that runs for ten minutes is no silence", async (t) => {
    const clock = new HandClock();
    const place = await acpRunner(t, { builds: { script: `open; ${TOOL}; while [ ! -e ../go ]; do sleep 0.02; done; say 'RESULT: built'; over; nap`, timeout: 3600 } }, { clock });
    const sid = await place.start("builds");
    await isUp(place, sid);
    await clock.advance(600_000);
    assert.equal(place.field(sid, "activity"), "processing");
    writeFileSync(join(place.folder, "go"), "");
    assert.equal((await place.over(sid))["result"], "built");
  });

  test("it is asked to end first, and what it says then is not lost", async (t) => {
    const clock = new HandClock();
    const place = await acpRunner(t, { polite: { script: 'open; mine=$id; hear; echo "$line" >&2; say "RESULT: half"; id=$mine; over cancelled; nap', timeout: 5 } }, { clock });
    const sid = await place.start("polite");
    await clock.advance(5000);
    const { activity, result } = await place.over(sid);
    // The limit has the last word.
    assert.deepEqual([activity, result, place.said(sid)], ["failed", "FAIL acp turn hard timeout after 5s", "RESULT: half"]);
    assert.deepEqual(JSON.parse(readFileSync(place.log(`${sid}.stderr.log`), "utf8")), { jsonrpc: "2.0", method: "session/cancel", params: { sessionId: "s" } });
  });

  test("the time for a message that it does not read is not longer than that", async (t) => {
    const clock = new HandClock();
    const place = await acpRunner(t, { deaf: { script: "hello; hear; result '{\"sessionId\": \"s\"}'; nap", timeout: 7 } }, { clock });
    const sid = await place.start("deaf", "x".repeat(900_000));
    await clock.advance(7000);
    assert.equal((await place.over(sid))["result"], "FAIL acp agent is not reading its input");
  });
});

describe("a stop", () => {
  test("ends the turn as soon as the agent agrees, and its conclusion counts", async (t) => {
    const clock = new HandClock();
    const place = await acpRunner(t, {
      hangs: HANGS,
      says: 'open; mine=$id; say "on it\\\\n"; hear; say "RESULT: stopped early"; id=$mine; over cancelled; nap',
    }, { clock });
    for (const [name, wanted] of [["hangs", "FAIL stopped"], ["says", "stopped early"]] as const) {
      const sid = await place.start(name);
      await isUp(place, sid);
      const before = clock.now(); // Ten times slower than ours: how fast the agent is does not matter.
      assert.deepEqual(await passing(clock, place.acp.stop(sid), 0.1), { status: 200, body: FINE });
      assert.ok(clock.now() - before < limits.ACP_CANCEL_WAIT_SEC * 1000);
      const { activity, result, expired, process_exit_code: exit } = Object.fromEntries(place.store.get(sid) ?? []);
      assert.deepEqual([activity, result, expired, exit], ["done", wanted, true, null]);
      assert.deepEqual([place.acp.runs(sid), await place.acp.send(sid, "x")], [false, GONE]);
    }
  });

  test("of an agent that does not care takes three seconds, and nothing of it is left", async (t) => {
    const clock = new HandClock();
    const place = await acpRunner(t, { deaf: `trap '' TERM; (sh -c 'echo $PPID' > ../child; nap) & ${DEAF}` }, { clock });
    const sid = await place.start("deaf");
    await isUp(place, sid);
    let child = 0;
    await until("its child runs", () => (child = Number(readFileSync(join(place.folder, "child"), { encoding: "utf8", flag: "a+" }))) > 1);
    const [began, stops] = [clock.now(), [place.acp.stop(sid), place.acp.stop(sid)]];
    assert.deepEqual(await place.acp.send(sid, "x"), GONE); // It takes nothing any more.
    for (const stop of stops) assert.equal((await passing(clock, stop)).status, 200);
    const spent = clock.now() - began;
    assert.ok(spent >= limits.ACP_CANCEL_WAIT_SEC * 1000 + 2000 && spent < 8000, `${spent}`);
    assert.deepEqual([place.field(sid, "result"), alive(child)], ["FAIL stopped", false]);
  });

  test("of an idle session is told as its end, and leaves its last turn as it was", async (t) => {
    const place = await acpRunner(t, { counts: COUNTS, fails: 'open; error 1 "no"; nap' });
    for (const [name, activity] of [["counts", "done"], ["fails", "failed"]] as const) {
      const sid = await place.start(name);
      const before = await place.over(sid);
      assert.deepEqual(await place.acp.stop(sid), { status: 200, body: FINE });
      assert.deepEqual(Object.fromEntries(place.store.get(sid) ?? []), { ...before, activity, expired: true });
      assert.deepEqual(await place.acp.stop(sid), { status: 200, body: FINE });
    }
  });

  test("counts more than all else, and of two the first", async (t) => {
    const clock = new HandClock();
    // It hears that it has to end, and goes on.
    const place = await acpRunner(t, { deaf: { script: 'open; say "on it\\\\n"; while hear; do echo x >> ../asked; done; nap', timeout: 5 } }, { clock });
    const sid = await place.start("deaf");
    await isUp(place, sid);
    await clock.advance(5000);
    await until("it is asked to end", () => existsSync(join(place.folder, "asked")));
    const ends = [place.acp.stop(sid), endAllIn(place.parts.places, "paihuo stopped")];
    await passing(clock, Promise.all(ends));
    assert.deepEqual([place.field(sid, "activity"), place.field(sid, "result")], ["done", "FAIL stopped"]);
    assert.equal(readFileSync(join(place.folder, "asked"), "utf8"), "x\n"); // Once is enough.
  });

  test("may let the agent exit, but that code says nothing about the turn", async (t) => {
    const place = await acpRunner(t, { leaves: 'open; say "on it\\\\n"; hear; (nap) & exit 7' });
    const sid = await place.start("leaves");
    await isUp(place, sid);
    await place.acp.stop(sid);
    assert.deepEqual([place.field(sid, "result"), place.field(sid, "process_exit_code")], ["FAIL stopped", null]);
  });

  test("in the last moment of a turn still ends it", async (t) => {
    let looks = 0;
    const stops: Promise<Answer>[] = [];
    class Slow extends Logs {
      override async read(sid: string): Promise<string> {
        looks += 1;
        if (looks === 2) stops.push(place.acp.stop(sid)); // The answer is there, and its conclusion is being looked for.
        return super.read(sid);
      }
    }
    const place: AcpRunner = await acpRunner(t, { counts: COUNTS }, { logs: (folder) => new Slow(folder) });
    const sid = await place.start("counts");
    const { activity, result, expired } = await place.over(sid);
    assert.deepEqual([activity, result, expired, place.acp.runs(sid)], ["done", "turn 1", true, false]);
    assert.deepEqual((await Promise.all(stops)).map(({ status }) => status), [200]);
  });

  test("is on the disk when it is told, also that of an idle session", async (t) => {
    let isSlow = false;
    const disk = async (path: string, text: string): Promise<void> => {
      if (isSlow) await new Promise((resolve) => setTimeout(resolve, 200));
      await replaceFile(path, text);
    };
    const place = await acpRunner(t, { counts: COUNTS }, { disk });
    const sid = await place.start("counts");
    await place.over(sid);
    isSlow = true;
    await place.acp.stop(sid);
    assert.match(place.readRegistry(), /"activity": "done"/);
  });

  test("leaves nobody behind who could write into the log", async (t) => {
    // It has a group of its own, so the signals for the agent do not reach it, and it has the same output.
    const loud = `line=$(say "RESULT: late\\\\n"); perl -e 'use POSIX; setsid(); exec @ARGV' /bin/sh -c 'n=0; while [ $n -lt 100 ]; do printf "%s\\n" "$1"; sleep 0.03; n=$((n+1)); done' x "$line" &`;
    const place = await acpRunner(t, { leaves: `open; ${loud} say "on it\\\\n"; hear; exit` });
    const sid = await place.start("leaves");
    await until("the other one writes", () => existsSync(place.log(`${sid}.md`)) && place.said(sid).includes("late"));
    await place.acp.stop(sid);
    const said = place.said(sid);
    await new Promise((resolve) => setTimeout(resolve, 200));
    assert.equal(place.said(sid), said);
  });

  test("works while a message is stuck", async (t) => {
    const place = await acpRunner(t, { deaf: "hello; hear; result '{\"sessionId\": \"s\"}'; nap" });
    const sid = await place.start("deaf", "x".repeat(900_000));
    assert.equal((await place.acp.stop(sid)).status, 200);
    assert.equal(place.field(sid, "result"), "FAIL stopped");
  });

  test("before the turn has begun: the agent never hears of it", async (t) => {
    const disk = new HandDisk();
    // It does not end when it is asked to, so it could still hear it.
    const place = await acpRunner(t, { counts: `trap '' TERM; hello; hear; result '{"sessionId": "s"}'; hear; echo "$line" > ../heard; nap` }, { disk: disk.write });
    const started = place.start("counts");
    await until("it is being written", () => disk.isBusy);
    const [sid = ""] = place.store.sids();
    const stopped = place.acp.stop(sid);
    await turn();
    await disk.end();
    assert.equal(await started, sid);
    await until("its end is being written", () => disk.isBusy);
    assert.deepEqual([place.field(sid, "result"), place.field(sid, "activity"), place.acp.runs(sid)], ["FAIL stopped", "done", false]);
    await disk.end();
    assert.deepEqual(await stopped, { status: 200, body: FINE });
    assert.ok(!existsSync(join(place.folder, "heard")));
  });

  test("of a session of an earlier paihuo only says that it is over", async (t) => {
    const place = await acpRunner(t, {}, { registry: { sessions: { "acp-old-1": { kind: "acp", activity: "waiting_for_input" }, "acp-old-2": { kind: "acp", activity: "failed" } } } });
    for (const [sid, activity] of [["acp-old-1", "done"], ["acp-old-2", "failed"]] as const) {
      assert.deepEqual(await place.acp.stop(sid), { status: 200, body: FINE });
      assert.deepEqual([place.field(sid, "activity"), place.field(sid, "expired")], [activity, true]);
    }
  });
});

test("an archive ends the session, and only its log stays", async (t) => {
  const place = await acpRunner(t, { counts: COUNTS, hangs: HANGS });
  for (const [name, result] of [["counts", "turn 1"], ["hangs", "FAIL stopped"]] as const) {
    const sid = await place.start(name);
    if (name === "counts") await place.over(sid);
    else await isUp(place, sid);
    assert.deepEqual(await archive({ ...place.parts, cli: nobody, a2a: nobody, acp: place.acp }, sid), { status: 200, body: FINE });
    const { archived, expired, activity, result: found } = Object.fromEntries(place.store.get(sid) ?? []);
    assert.deepEqual([archived, expired, activity, found, place.acp.runs(sid)], [true, true, "done", result, false]);
    assert.deepEqual(await place.acp.send(sid, "x"), GONE);
    assert.ok(existsSync(place.log(`${sid}.md`)));
  }
});

test("an agent that is just being started when paihuo ends does not outlive it", async (t) => {
  const place = await acpRunner(t, { hangs: `echo $$ > ../pid; ${HANGS}` });
  const { agents, places } = place.parts;
  const { promise, resolve } = Promise.withResolvers<void>();
  // Until it is known that it runs, the end has begun.
  const slow = {
    start: async (command: AgentCommand) => {
      const started = await agents.start(command);
      await promise;
      return started;
    },
  } as unknown as Agents;
  const asked = new Acp({ ...place.parts, agents: slow }).start(task("hangs"));
  const pid = (): number => (existsSync(join(place.folder, "pid")) ? Number(readFileSync(join(place.folder, "pid"), "utf8")) : 0);
  await until("it runs", () => pid() > 1);
  const end = endAllIn(places, "paihuo stopped");
  resolve();
  assert.deepEqual(await asked, { status: 503, body: { error: "paihuo is stopping" } });
  await end;
  assert.deepEqual([alive(pid()), places.all(), place.store.sids()], [false, [], []]);
  assert.equal((await place.acp.start(task("hangs"))).status, 503);
});

test("an agent that still answers when paihuo ends begins no session", async (t) => {
  const waits = "touch ../asked; while [ ! -e ../go ]; do sleep 0.02; done";
  const place = await acpRunner(t, { slow: `trap '' TERM; hello; hear; ${waits}; result '{"sessionId": "s"}'; nap` });
  const asked = place.acp.start(task("slow"));
  await until("it is asked for a session", () => existsSync(join(place.folder, "asked")));
  const end = endAllIn(place.parts.places, "paihuo stopped");
  writeFileSync(join(place.folder, "go"), "");
  assert.deepEqual(await asked, { status: 503, body: { error: "paihuo is stopping" } });
  await end;
  assert.deepEqual(place.store.sids(), []);
});

test("one that gets a place only when paihuo ends is not started any more", async (t) => {
  const place = await acpRunner(t, { slow: `trap 'touch ../asked; sleep 0.3; exit' TERM; open; error 1 no; hear`, counts: COUNTS }, { most: 1 });
  await place.over(await place.start("slow"));
  const commands: AgentCommand[] = [];
  const none = { start: async (command: AgentCommand) => ({ agent: null, reason: `${commands.push(command)}` }) } as unknown as Agents;
  const asked = new Acp({ ...place.parts, agents: none }).start(task("counts"));
  await until("the other one has to go", () => existsSync(join(place.folder, "asked")));
  await endAllIn(place.parts.places, "paihuo stopped");
  assert.deepEqual([(await asked).status, commands], [503, []]);
});

describe("an idle session", () => {
  /** Not only that it is still there: to end an agent takes a moment. */
  const isOpen = ({ parts }: AcpRunner, sid: string): boolean => parts.places.get(sid)?.isClosed === false;

  test("ends after a quarter of an hour, and only then", async (t) => {
    const clock = new HandClock();
    const place = await acpRunner(t, { counts: COUNTS }, { clock });
    const sid = await place.start("counts");
    await place.over(sid);
    await clock.advance(limits.ACP_IDLE_TTL_SEC * 1000 - 1000);
    assert.equal((await place.acp.send(sid, "x")).status, 200);
    const before = await place.over(sid);
    await clock.advance(limits.ACP_IDLE_TTL_SEC * 1000 - 1000);
    assert.equal(isOpen(place, sid), true);
    await clock.advance(1000);
    assert.equal(isOpen(place, sid), false);
    assert.deepEqual(await place.left(sid), { ...before, activity: "done", expired: true });
    assert.deepEqual(await place.acp.send(sid, "x"), GONE);
  });

  test("whose agent still says something is not idle", async (t) => {
    const clock = new HandClock();
    const place = await acpRunner(t, { talks: 'open; over; while [ ! -e ../go ]; do sleep 0.02; done; update "\\"plan\\""; echo said >&2; nap' }, { clock });
    const sid = await place.start("talks");
    await place.over(sid);
    await clock.advance(600_000);
    writeFileSync(join(place.folder, "go"), "");
    await until("it has said something", () => place.parts.places.all().every(({ heardAt }) => heardAt >= 600_000));
    await clock.advance(limits.ACP_IDLE_TTL_SEC * 1000 - 5000);
    assert.equal(isOpen(place, sid), true);
    await clock.advance(6000);
    await place.left(sid);
  });

  test("whose agent exits is over, with its exit code", async (t) => {
    const place = await acpRunner(t, {
      leaves: 'open; say "RESULT: one"; over; exit 4', closes: 'open; say "RESULT: one"; over; exec 1>&-; sleep 0.2; exit 6',
      later: 'open; say "RESULT: one"; over; sleep 0.3; exit 5',
    });
    for (const [name, exit] of [["leaves", 4], ["closes", 6], ["later", 5]] as const) {
      const sid = await place.start(name);
      const { activity, result, expired, process_exit_code: code } = await place.left(sid);
      assert.deepEqual([activity, result, expired, code], ["done", "one", true, exit]);
      assert.deepEqual(await place.acp.send(sid, "x"), GONE);
    }
  });
});

describe("the places", () => {
  test("an idle session keeps its place, but not one whose last turn has failed", async (t) => {
    const place = await acpRunner(t, { counts: COUNTS, fails: 'open; error 1 "no"; hear; over; nap' });
    assert.equal(limits.ACP_MAX_CONCURRENT, 4);
    const sids = [await place.start("counts"), await place.start("fails"), await place.start("fails"), await place.start("counts")];
    for (const sid of sids) await place.over(sid);
    const next = await place.start("counts");
    await place.over(next);
    // The one that is idle for longest has gone, and what it has said stays.
    assert.deepEqual(sids.map((sid) => place.acp.runs(sid)), [true, false, true, true]);
    assert.deepEqual([place.field(sids[1] ?? "", "activity"), place.field(sids[1] ?? "", "expired")], ["failed", true]);
    assert.equal((await place.acp.send(sids[2] ?? "", "x")).status, 200);
    assert.equal((await place.over(sids[2] ?? ""))["activity"], "waiting_for_input");
    assert.deepEqual(await place.acp.start(task("counts")), FULL);
    await place.acp.stop(next);
    await place.start("counts");
  });

  test("one of a batch gives way as soon as its turn is over, also after a later one", async (t) => {
    const place = await acpRunner(t, { counts: COUNTS }, { most: 1 });
    const line = { ms: 20_000, joined: () => undefined };
    const first = await place.start("counts", "x", { line });
    const second = await place.start("counts", "x", { line });
    assert.equal(place.field(first, "activity"), "done");
    await place.over(second);
    await place.acp.send(second, "x");
    assert.equal((await place.over(second))["result"], "turn 2");
    await place.start("counts");
    assert.equal((await place.left(second))["result"], "turn 2");
    assert.deepEqual(await place.acp.start(task("counts")), FULL);
  });

  test("one that has waited in line is started as the config is then", async (t) => {
    const place = await acpRunner(t, { hangs: HANGS, counts: COUNTS }, { most: 1 });
    const first = await place.start("hangs");
    const later = place.acp.start(task("counts"), { ms: 20_000, joined: () => undefined });
    await new Promise((resolve) => setTimeout(resolve, 20));
    writeFileSync(join(place.folder, "acp-targets.json"), "[]");
    await place.acp.stop(first);
    assert.deepEqual(await later, { status: 400, body: { error: "unknown acp target" } });
    assert.deepEqual(place.parts.places.all(), []);
  });
});
