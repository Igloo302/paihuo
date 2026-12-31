/** One process that speaks ACP, however badly. What a session makes of it is in acp.test.ts. */

import assert from "node:assert/strict";
import { closeSync, openSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { AcpAgent, LINE_MAX } from "../src/core/acp-agent.ts";
import type { Witness } from "../src/core/acp-agent.ts";
import { REOPEN_MS, START_MS, openAgain } from "../src/core/acp-opening.ts";
import { AcpError, LateError } from "../src/core/acp-words.ts";
import type { Permission, Way } from "../src/core/acp-words.ts";
import { ErrorLog } from "../src/core/error-log.ts";
import { HandClock, systemClock } from "../src/os/clock.ts";
import type { Clock } from "../src/os/clock.ts";
import { pythonStr, writeJson } from "../src/os/json.ts";
import type { JsonObject } from "../src/os/json.ts";
import { isLocked } from "../src/os/lock.ts";
import { Agents } from "../src/os/process.ts";
import { acpVectors, passing, speaker } from "./acp-help.ts";
import { folder, longestMs, until } from "./help.ts";
import { full } from "./store-help.ts";

interface Options {
  readonly clock?: Clock;
  readonly permission?: () => Permission | null;
  readonly flush?: () => void;
  readonly command?: string;
  /** By default it only notes what it hears. */
  readonly hear?: (update: JsonObject) => Promise<unknown>;
  readonly witness?: Witness;
}

async function begun(t: TestContext, script: string, options: Options = {}) {
  const { clock = systemClock, permission = () => "work", flush = () => undefined, command = "/bin/sh", hear, witness } = options;
  const place = folder(t);
  const [errors, agents, said, heard] = [join(place, "errors.log"), new Agents(clock), [] as string[], [] as JsonObject[]];
  const args = [speaker(place, "agent", script)];
  t.after(() => (clock instanceof HandClock ? passing(clock, agents.endAll()) : agents.endAll()));
  const start = () => AcpAgent.start(
    { agents, clock, say: (line) => void said.push(line) },
    { cmd: command, args, folder: place, env: process.env, errors },
    { hear: hear ?? ((update) => void heard.push(update)), flush, permission, ...(witness === undefined ? {} : { witness }) },
  );
  return { place, errors, said, heard, start, agent: await start() };
}

/** What a promise fails with, in the words that the user gets. */
async function whyNot(agent: AcpAgent, work: Promise<unknown>): Promise<string> {
  const error = await work.then(() => assert.fail("it has worked"), (reason: unknown) => reason);
  return agent.describe(error);
}

test("the limits are those of paihuo.py", () => {
  const { limits } = acpVectors;
  assert.deepEqual([START_MS, REOPEN_MS, LINE_MAX], [limits.ACP_INIT_TIMEOUT_SEC * 1000, limits.ACP_REOPEN_SEC * 1000, limits.ACP_LINE_MAX]);
});

function alive(pid: number): boolean {
  try {
    return process.kill(pid, 0);
  } catch {
    return false;
  }
}

describe("an agent", () => {
  test("answers, whatever else it says in between", async (t) => {
    const { agent, heard } = await begun(t, `
      echo "loading ..."; send '[1]'; send '{"id": 99, "result": 1}'; send '{"id": "1", "result": "text"}'; send '{"id": [1], "result": 0}'; send '{}'
      hear; send '{"method": 5}'; send '{"method": "no/such"}'; send '{"method": "session/update"}'; printf '{"id": 1.0, "result"'; sleep 0.1; send ': {"a": 1}}'
      hear; say one; result null; result '"twice"'
      hear; error -32603 "no credit left"
      hear; echo "$line" >&2; result '{}'; nap`);
    const ask = async (method: string, params = {}) => writeJson(await agent.request(method, params, 10_000));
    assert.deepEqual([await ask("one"), await ask("two")], ['{"a": 1}', "null"]);
    assert.deepEqual(heard.map((update) => writeJson(update)), ['{"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "one"}}']);
    const fault = await agent.request("three", {}, 10_000).catch((error: unknown) => error);
    assert.ok(fault instanceof AcpError);
    assert.equal(await agent.describe(fault), "acp error -32603: no credit left");
    await ask("four", { text: "派活\n\u2028\ud83d" });
    await agent.kill();
    assert.equal(agent.exit, null); // It was ended by us.
  });

  test("may say true for the number 1, as in Python", async (t) => {
    const { agent } = await begun(t, 'hear; send \'{"id": true, "result": "one"}\'; hear; send \'{"id": true, "result": "old"}\'; result \'"two"\'; nap');
    assert.deepEqual([await agent.request("one", {}, 10_000), await agent.request("two", {}, 10_000)], ["one", "two"]);
  });

  test("gets an answer to everything that it asks for", async (t) => {
    let permission: Permission | null = "readonly";
    const { agent, place } = await begun(t, `
      ask() { send '{"id": "q", "method": "session/request_permission", "params": {"options": [{"kind": "allow_once", "optionId": "a"}, {"kind": "reject_once", "optionId": "r"}]}}'; IFS= read -r line; echo "$line" >> heard; }
      hear; mine=$id; ask; send '{"id": 7, "method": "fs/read_text_file"}'; IFS= read -r line; echo "$line" >> heard; id=$mine; result 1
      hear; mine=$id; ask; id=$mine; result 1; nap`, { permission: () => permission });
    await agent.request("one", {}, 10_000);
    permission = null;
    await agent.request("two", {}, 10_000);
    assert.deepEqual(readFileSync(join(place, "heard"), "utf8").trimEnd().split("\n"), [
      '{"jsonrpc": "2.0", "id": "q", "result": {"outcome": {"outcome": "selected", "optionId": "r"}}}',
      '{"jsonrpc": "2.0", "id": 7, "error": {"code": -32601, "message": "method not found"}}',
      '{"jsonrpc": "2.0", "id": "q", "result": {"outcome": {"outcome": "cancelled"}}}',
    ]);
  });

  test("may ask for nothing any more once it has to end", async (t) => {
    const { agent, place } = await begun(t, `
      hear; send '{"id": "q", "method": "session/request_permission", "params": {"options": [{"kind": "allow_once", "optionId": "a"}]}}'; IFS= read -r line; echo "$line" > heard; nap`);
    agent.takeOver();
    await agent.tell("session/cancel", {});
    await until("it has an answer", () => (statSync(join(place, "heard"), { throwIfNoEntry: false })?.size ?? 0) > 0);
    assert.match(readFileSync(join(place, "heard"), "utf8"), /"cancelled"/);
  });
});

describe("the words for an agent that fails", () => {
  test("with its exit code and the end of its errors", async (t) => {
    const { agent } = await begun(t, 'hear; echo "x" >&2; echo "no such login " >&2; exit 3');
    assert.equal(await whyNot(agent, agent.request("one", {}, 10_000)), "acp process exited (exit code 3)\nx\nno such login");
    assert.equal(await whyNot(agent, agent.request("two", {}, 10_000)), "acp process exited (exit code 3)\nx\nno such login");
    assert.deepEqual([agent.isGone, agent.hasExited], [true, true]);
    await agent.kill();
    assert.equal(agent.exit, 3);
  });

  test("if it ends in the middle of a message to it", async (t) => {
    // First nobody reads any more, and a moment later it is gone.
    const { agent } = await begun(t, "sleep 0.1; exec 0<&-; sleep 0.1; echo why >&2; exit 3");
    const { sent } = agent.ask("session/prompt", { text: "x".repeat(3_000_000) });
    assert.equal(await whyNot(agent, sent), "acp process exited (exit code 3)\nwhy");
  });

  test("with errors that come a moment after its end", async (t) => {
    const { agent } = await begun(t, "hear; (exec 1>&-; sleep 0.2; echo late >&2) & exit 3");
    assert.equal(await whyNot(agent, agent.request("one", {}, 10_000)), "acp process exited (exit code 3)\nlate");
  });

  test("if it cannot even start", async (t) => {
    await assert.rejects(begun(t, "", { command: "/nonexistent/agent" }), { message: "[Errno 2] No such file or directory: '/nonexistent/agent'" });
  });

  test("if it does not answer in time, and a late answer does no harm", async (t) => {
    const { agent } = await begun(t, 'hear; sleep 0.3; result 1; hear; result 2; nap');
    const late = agent.request("session/new", {}, 20);
    await assert.rejects(late, LateError);
    assert.equal(await whyNot(agent, late), "session/new timed out");
    assert.equal(await agent.request("two", {}, 10_000), 2);
  });

  test("if it does not read", async (t) => {
    const clock = new HandClock();
    const { agent } = await begun(t, "nap", { clock });
    const { sent } = agent.ask("session/prompt", { text: "x".repeat(3_000_000) }, 5000);
    const said = whyNot(agent, sent);
    await clock.advance(5000);
    assert.equal(await said, "acp agent is not reading its input");
    await assert.rejects(sent, LateError);
  });

  test("if it reads no more but goes on", async (t) => {
    const { agent } = await begun(t, "hear; exec 0<&-; result 1; nap");
    await agent.request("one", {}, 10_000);
    assert.equal(await whyNot(agent, agent.request("two", {}, 10_000)), "[Errno 32] Broken pipe");
  });

  test("if it closes its output but goes on: no exit code yet", async (t) => {
    const { agent } = await begun(t, "hear; exec 1>&-; nap");
    assert.equal(await whyNot(agent, agent.request("one", {}, 10_000)), "acp process exited");
    assert.deepEqual([agent.isGone, agent.hasExited], [true, false]);
  });

  test("if something that it leaves behind holds its output open", async (t) => {
    const { agent } = await begun(t, "hear; (nap) & exit 4");
    assert.match(await whyNot(agent, agent.request("one", {}, 10_000)), /^acp process exited \(exit code 4\)$/);
  });

  test("if nobody can take what it says", async (t) => {
    const { agent, place, heard } = await begun(t, "hear; say one; while [ ! -e go ]; do sleep 0.02; done; say two; nap", {
      flush: () => {
        throw full();
      },
    });
    assert.match(await whyNot(agent, agent.request("one", {}, 10_000)), /^acp reader failed: \[Errno 28\] No space left on device/);
    const before = agent.heardAt;
    writeFileSync(join(place, "go"), "");
    await until("it goes on", () => agent.heardAt > before);
    assert.equal(heard.length, 1); // Nobody listens any more.
  });
});

test("a line without an end harms nobody but its agent", async (t) => {
  const { agent, heard } = await begun(t, "hear; say one; head -c 100000000 /dev/zero | tr '\\0' x; say two; hear; echo \"$line\" > heard; nap");
  const before = process.memoryUsage().rss;
  const asked = whyNot(agent, agent.request("one", {}, 30_000));
  const longest = await longestMs(asked);
  assert.equal(await asked, "acp message larger than 16000000 bytes");
  assert.ok(longest < 1000, `${longest} ms`); // About 30 on a fast computer.
  assert.ok(process.memoryUsage().rss - before < 300_000_000); // Not all of it was in memory, or there would be more than one copy.
  assert.equal(heard.length, 1);
  await agent.tell("session/cancel", {}); // It can still be told to end.
});

test("a message may be nested as deeply as an old Python can read it, and a deeper one ends the turn with a reason", async (t) => {
  const { agent, place } = await begun(t, `
    ask() { inner=$(head -c $1 /dev/zero | tr '\\0' '['); send "{\\"id\\": \\"q\\", \\"method\\": \\"session/request_permission\\", \\"params\\": $inner$(echo "$inner" | tr '[' ']')}"; }
    hear; mine=$id; ask 980; hear; echo "$line" > heard; id=$mine; result 1; hear; ask 1000; nap`);
  assert.equal(await agent.request("one", {}, 10_000), 1);
  assert.match(readFileSync(join(place, "heard"), "utf8"), /"id": "q", "result"/);
  assert.equal(await whyNot(agent, agent.request("two", {}, 10_000)), "acp message nested too deeply");
});

test("one that only asks and never reads its answers does not fill our memory", async (t) => {
  let asked = 0;
  const witness: Witness = { line: () => undefined, asked: () => void (asked += 1), answered: () => undefined, errorsMax: 0 };
  await begun(t, 'yes \'{"id": "q", "method": "session/request_permission"}\'', { witness });
  await until("nobody listens to it any more", async () => {
    const before = asked; // A few thousand answers are on their way to it, but it would go on for ever.
    await new Promise((resolve) => setTimeout(resolve, 200));
    return asked > 0 && asked === before;
  });
});

test("one that never stops talking keeps nobody waiting", async (t) => {
  const { agent, heard } = await begun(t, `hear; line=$(say "one of many"); yes "$line" & sleep 1; result 1; nap`);
  const asked = agent.request("one", {}, 60_000).catch(() => null); // Its answer may stand in the middle of a line.
  const longest = await longestMs(Promise.race([asked, new Promise((resolve) => setTimeout(resolve, 2000))]));
  assert.ok(heard.length > 1000 && longest < 1000, `${heard.length} ${longest} ms`);
  await agent.kill();
});

test("what comes next waits until somebody is done with an update", async (t) => {
  const order: string[] = [];
  const hear = async (update: JsonObject): Promise<void> => {
    order.push("begins");
    await new Promise((resolve) => setTimeout(resolve, 50));
    order.push(`has ${pythonStr(update.get("sessionUpdate") ?? null)}`);
  };
  const { agent } = await begun(t, "hear; update '\"a\"'; update '\"b\"'; result 1; nap", { hear, flush: () => void order.push("flush") });
  await agent.request("one", {}, 10_000);
  assert.deepEqual(order.filter((what) => what !== "flush"), ["begins", "has a", "begins", "has b"]);
});

test("who checks an agent sees each line, what it asks for, its answers and more of its errors", async (t) => {
  const seen: string[] = [];
  const witness: Witness = {
    line: (line) => void seen.push(`line ${line.toString("latin1")}`),
    asked: (method) => void seen.push(`asked ${pythonStr(method)}`),
    answered: (method, answer) => void seen.push(`answered ${method} ${writeJson(answer)}`),
    errorsMax: 5000,
  };
  const script = `echo debug; hear; mine=$id; send '{"id": 5, "method": "fs/read"}'; hear; id=$mine; printf '%06000d' 7 >&2; result 1; hear; error 5 no; nap`;
  const { agent } = await begun(t, script, { witness });
  await agent.request("one", {}, 10_000);
  await assert.rejects(agent.request("two", {}, 10_000), AcpError);
  const [debug, , asked, , answered, ...more] = seen;
  assert.deepEqual([debug, asked, answered, more.length], ["line debug", "asked fs/read", "answered one 1", 1]);
  assert.equal(await agent.kill(), "asked");
  assert.equal(agent.errors, `${"0".repeat(4999)}7`);
});

describe("an old conversation", () => {
  const QUIET = acpVectors.limits.ACP_REPLAY_QUIET_SEC * 1000;
  /** Says something all the time, until the test wants it to end. */
  const REPEATS = "hear; result '{}'; while [ ! -e go ]; do say old; sleep 0.02; done; say last; nap";

  /** Time goes on only when the test says so. */
  const open = async (t: TestContext, script: string, ways: readonly Way[] = ["load"], ms = 10_000) => {
    const clock = new HandClock();
    const place = await begun(t, script, { clock });
    const asked = { isOver: false };
    const work = openAgain(place.agent, ways, clock, { cwd: place.place }, { conversation: "c", end: ms }).finally(() => (asked.isOver = true));
    work.catch(() => undefined);
    /** Some time later the agent has said something again. */
    const later = async (): Promise<void> => {
      await clock.advance(QUIET - 1);
      await until("it says more", () => place.agent.heardAt === clock.now());
    };
    return { ...place, clock, work, asked, later };
  };

  test("is open when the agent has repeated all of it", async (t) => {
    const { place, work, asked, later, heard, clock } = await open(t, REPEATS);
    await until("it has begun", () => heard.length > 0);
    for (let n = 0; n < 5; n += 1) await later();
    writeFileSync(join(place, "go"), "");
    await until("it is done", () => writeJson(heard.at(-1) ?? null).includes("last"));
    await clock.advance(QUIET - 1);
    assert.equal(asked.isOver, false);
    await clock.advance(1);
    await work;
  });

  test("is not, if that does not come to an end", async (t) => {
    const { agent, work, asked, later, heard } = await open(t, REPEATS, ["load"], 3 * QUIET);
    await until("it has begun", () => heard.length > 0);
    while (!asked.isOver) await later();
    assert.equal(await whyNot(agent, work), "session/load does not come to an end");
  });

  test("nor if the agent ends right after its answer", async (t) => {
    const { agent, work, clock } = await open(t, "hear; result '{}'; exit 4");
    await agent.gone;
    assert.equal(await passing(clock, whyNot(agent, work)), "acp process exited (exit code 4)");
  });

  test("the limit is one for both ways", async (t) => {
    const script = 'hear; while [ ! -e go ]; do sleep 0.02; done; error -32601 "no such method"; hear; say again; nap';
    const { agent, place, work, asked, heard, clock } = await open(t, script, ["resume", "load"]);
    await clock.advance(6000);
    writeFileSync(join(place, "go"), "");
    await until("it is asked again", () => heard.length > 0);
    await clock.advance(3999);
    assert.equal(asked.isOver, false);
    await clock.advance(1);
    assert.equal(await whyNot(agent, work), "session/load timed out");
  });
});

describe("the log of the errors", () => {
  test("has a limit, together with what is there from an earlier agent, and the last ones are known", async (t) => {
    const limits = acpVectors.limits;
    const { agent, errors, start } = await begun(t, "hear; head -c 1990000 /dev/zero | tr '\\0' a >&2; result 1; hear; head -c 40000 /dev/zero | tr '\\0' b >&2; exit 1");
    await agent.request("one", {}, 10_000);
    const words = await whyNot(agent, agent.request("two", {}, 10_000));
    assert.equal(words, `acp process exited (exit code 1)\n${"b".repeat(limits.ACP_STDERR_TAIL)}`);
    await agent.kill();
    const { size, mode } = statSync(errors);
    assert.ok(size > 1_900_000 && size <= limits.ACP_STDERR_MAX, `${size}`);
    assert.equal(mode & 0o777, 0o600);
    const next = await start();
    await next.request("one", {}, 10_000);
    await next.kill();
    assert.ok(statSync(errors).size <= limits.ACP_STDERR_MAX);
  });

  test("has the last words, too", async (t) => {
    const { agent, errors } = await begun(t, "trap 'head -c 300000 /dev/zero | tr \"\\0\" b >&2; exit' TERM; hear; result 1; hear");
    await agent.request("one", {}, 10_000);
    await agent.kill();
    assert.equal(statSync(errors).size, 300_000);
  });

  test("is locked as long as the agent runs, but not by what it leaves behind", async (t) => {
    // The child has a group of its own, and every file that the agent has open.
    const { agent, errors, place, start } = await begun(t, `hear; perl -e 'use POSIX; setsid(); open(F, ">pid"); print F $$; close(F); sleep 30' & result 1; nap`);
    await agent.request("one", {}, 10_000);
    let pid = 0;
    await until("the child runs", () => (pid = Number(readFileSync(join(place, "pid"), { encoding: "utf8", flag: "a+" }))) > 1);
    t.after(() => alive(pid) && process.kill(pid, "SIGKILL"));
    assert.equal(await isLocked(errors), true);
    await assert.rejects(start(), /another program/);
    await Promise.all([agent.kill(), agent.kill()]);
    assert.deepEqual([await isLocked(errors), alive(pid)], [false, true]);
    await (await start()).kill();
  });

  test("a disk that does not take them ends nothing, and the last ones are known all the same", (t) => {
    const path = join(folder(t), "x");
    writeFileSync(path, "");
    const [fd, said] = [openSync(path, "r"), [] as string[]]; // Nobody can write to it.
    t.after(() => closeSync(fd));
    const log = new ErrorLog({ fd, release: async () => undefined }, (line) => void said.push(line));
    for (const words of ["one ", "two "]) log.read(Buffer.from(words));
    assert.deepEqual([log.last(), said.length], ["one two", 1]);
    assert.match(said[0] ?? "", /^cannot write a log: \[Errno 9\]/);
  });

  test("the end of them is there, in whatever pieces they have come", () => {
    const all = Array.from({ length: 3000 }, (_, n) => `${n},`).join("");
    for (const size of [1, 7, 1999, 2000, 2001, 4001, all.length]) {
      const fd = openSync("/dev/null", "w");
      const log = new ErrorLog({ fd, release: async () => closeSync(fd) }, (line) => assert.fail(line));
      for (let at = 0; at < all.length; at += size) log.read(Buffer.from(all.slice(at, at + size)));
      assert.equal(log.last(), all.slice(-2000), `${size}`);
      closeSync(fd);
    }
  });
});
