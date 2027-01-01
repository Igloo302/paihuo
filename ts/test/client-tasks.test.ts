/** What becomes of the tasks that A2A clients give to our agents. How they are told of it is in a2a-server.test.ts, and side-a2a-server.test.ts compares all of it with paihuo.py. */

import assert from "node:assert/strict";
import { existsSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import type { A2aError, Answer, Caller } from "../src/core/core.ts";
import type { Acp } from "../src/core/acp.ts";
import type { Cli } from "../src/core/cli.ts";
import { ClientTasks } from "../src/core/client-tasks.ts";
import { ControlPlane } from "../src/core/control-plane.ts";
import { Logs } from "../src/core/logs.ts";
import { Store } from "../src/core/store.ts";
import type { StoreParts } from "../src/core/store.ts";
import { systemClock } from "../src/os/clock.ts";
import { replaceFile } from "../src/os/files.ts";
import { Queue } from "../src/os/queue.ts";
import { HANGS, writeSpeakers } from "./acp-help.ts";
import type { Speakers } from "./acp-help.ts";
import { shell, talker, writeTargets } from "./cli-help.ts";
import type { Target } from "./cli-help.ts";
import { entryOf, installation } from "./core-help.ts";
import type { Installation } from "./core-help.ts";
import { until } from "./help.ts";
import { request, routesOf, textOf } from "./route-help.ts";
import { full, handStore } from "./store-help.ts";

/** Says how many messages it has had, and the last one. */
const ECHO = 'open; n=1; while :; do t=${line#*\'"text": "\'}; t=${t%\'"}]}}\'}; say "$n: $t\\\\nRESULT: $t"; over; n=$((n+1)); hear; done';
/** Ends its first turn at once, and each other one only if it is asked to. */
const HANGS_LATER = 'open; say "one"; over; while hear; do mine=$id; say "more"; hear; id=$mine; over cancelled; done';
const SLEEPS = "echo started; n=0; while [ $n -lt 300 ]; do sleep 0.1; n=$((n+1)); done";
const FORGETS = "new session: the agent does not remember the earlier tasks";

interface Told {
  readonly id: string;
  readonly contextId: string;
  readonly status: { readonly state: string; readonly timestamp: string; readonly message?: { readonly parts: readonly { readonly text: string }[] } };
  readonly artifacts?: readonly { readonly parts: readonly { readonly text: string }[] }[];
  readonly metadata: { readonly paihuo: { readonly sid: string; readonly result: string; readonly note?: string } };
}
type Heard = { readonly result?: { readonly task?: Told; readonly tasks?: readonly Told[] } & Partial<Told>; readonly error?: { readonly code: number; readonly message: string } };
type Way = { readonly context?: string; readonly task?: string; readonly atOnce?: boolean; readonly extra?: object; readonly gone?: AbortSignal };

const me: Caller = { hop: false, may: "all", gone: new AbortController().signal };
const stateOf = ({ status }: Told): string => status.state.replace("TASK_STATE_", "");
/** The words of the agent, or why there are none. */
const wordsOf = ({ artifacts, status }: Told): string | undefined => (artifacts?.[0] ?? status.message)?.parts[0]?.text;
const brief = (task: Told): readonly (string | undefined)[] => [stateOf(task), wordsOf(task)];

interface Options {
  readonly acp?: Speakers;
  readonly cli?: readonly Target[];
  readonly disk?: StoreParts["disk"];
  readonly registry?: object;
}

/** paihuo with these agents, asked as an A2A client asks it. */
async function offered(t: TestContext, { acp = {}, cli = [], disk, registry = {} }: Options) {
  let end = async (): Promise<void> => undefined;
  t.after(() => end()); // Before the folder goes, or a last write would bring it back.
  const { folder, said, say, log } = installation(t, registry);
  writeSpeakers(folder, acp);
  writeTargets(folder, cli);
  const core = await Core.prepare({ folder, home: folder, keepDays: 0, clock: systemClock, say, environment: process.env, ...(disk === undefined ? {} : { disk }) });
  await core.begin();
  end = async () => {
    await core.stopAgents();
    await core.end();
  };
  const handler = routesOf(core, say);
  const rpc = async (target: string, method: string, params: object = {}, gone = me.gone): Promise<Heard> => {
    const body = JSON.stringify({ jsonrpc: "2.0", id: 1, method, params });
    return JSON.parse(await textOf(await handler(request("POST", `/a2a/${target}/`, { body, gone })))) as Heard;
  };
  const sent = (target: string, text: string, { context, task, atOnce = false, extra, gone }: Way = {}): Promise<Heard> => {
    const message = { messageId: "m", role: "ROLE_USER", parts: [{ text }], contextId: context, taskId: task };
    return rpc(target, "SendMessage", { message, configuration: { returnImmediately: atOnce }, metadata: { paihuo: extra } }, gone);
  };
  const right = <T>(found: T | undefined, heard: Heard): T => found ?? assert.fail(JSON.stringify(heard));
  const send = async (target: string, text: string, way?: Way): Promise<Told> => {
    const heard = await sent(target, text, way);
    return right(heard.result?.task, heard);
  };
  const refused = async (answer: Promise<Heard>): Promise<readonly [number, string]> => {
    const heard = await answer;
    const { code, message } = right(heard.error, heard);
    return [code, message];
  };
  const task = async (target: string, id: string): Promise<Told> => {
    const heard = await rpc(target, "GetTask", { id });
    return right(heard.result, heard) as Told;
  };
  const list = async (target: string, params: object = {}): Promise<readonly Told[]> => {
    const heard = await rpc(target, "ListTasks", params);
    return right(heard.result?.tasks, heard);
  };
  const over = async (target: string, id: string): Promise<Told> => {
    await until(`the end of ${id}`, async () => stateOf(await task(target, id)) !== "WORKING");
    return task(target, id);
  };
  const entry = (sid: string): Record<string, unknown> => {
    const { sessions } = JSON.parse(readFileSync(join(folder, "registry.json"), "utf8")) as { sessions: Record<string, Record<string, unknown>> };
    return sessions[sid] ?? {};
  };
  return { core, folder, said, log, rpc, sent, send, refused, task, list, over, entry };
}

test("a message is a task that is over when its answer comes, unless somebody wants that at once", async (t) => {
  const { send, task, over, entry } = await offered(t, { acp: { echo: ECHO }, cli: [shell("echo", 'sleep 0.2; echo "RESULT: $1"')] });
  for (const [target, words] of [["acp:echo", "1: hi\nRESULT: hi"], ["cli:echo", "RESULT: hi"]] as const) {
    const done = await send(target, "hi", { context: "c" });
    assert.deepEqual([done.contextId, brief(done), done.metadata.paihuo], ["c", ["COMPLETED", words], { sid: done.id, result: "hi" }]);
    assert.deepEqual(await task(target, done.id), done);
    const { inbound, expired } = entry(done.id) as { inbound: { context: string; turns: object[] }; expired: boolean };
    assert.deepEqual([Object.keys(inbound), inbound.turns.length, expired], [["context", "turns"], 1, target === "cli:echo"]);
  }
  const now = await send("cli:echo", "late", { atOnce: true });
  assert.deepEqual([brief(now), now.metadata.paihuo.result], [["WORKING", undefined], ""]);
  assert.match(now.contextId, /^[0-9a-f-]{36}$/);
  assert.deepEqual(brief(await over("cli:echo", now.id)), ["COMPLETED", "RESULT: late"]);
});

describe("a context", () => {
  test("goes on in the same session, and each task keeps its own words", async (t) => {
    const { send, task, list, core, over, log } = await offered(t, { acp: { echo: ECHO }, cli: [talker("ours", 'echo "$1 $2 $3"')] });
    for (const target of ["acp:echo", "cli:ours"]) {
      const [one, two] = [await send(target, "one", { context: "c" }), await send(target, "two", { context: "c" })];
      assert.equal(two.id, `${one.id}.2`);
      assert.deepEqual((await core.send(me, { sid: one.id, text: "three" })).status, 200); // Somebody else goes on with it.
      const three = await over(target, `${one.id}.3`);
      const said = target === "acp:echo" ? ["1: one\nRESULT: one", "2: two\nRESULT: two", "3: three\nRESULT: three"] : [/^--new \S+ one$/, /^--resume \S+ two$/, /^--resume \S+ three$/];
      for (const [n, found] of [one, two, three].entries()) {
        const words = said[n] ?? "";
        if (typeof words === "string") assert.equal(wordsOf(found), words);
        else assert.match(wordsOf(found) ?? "", words);
        assert.deepEqual(await task(target, found.id), found);
      }
      assert.deepEqual((await list(target, { includeArtifacts: true })), [three, two, one]);
      assert.deepEqual([1, 2, 3].map((n) => existsSync(log(`${one.id}.${n}.md`))), [true, true, false]);
      assert.equal((await send(target, "four", { context: "c" })).id, `${one.id}.4`);
      assert.equal((await send(target, "five", { context: "d" })).id.includes("."), false);
    }
  });

  test("goes on in a new session if the old one is over, and says so", async (t) => {
    const { send, core, sent, refused } = await offered(t, { acp: { echo: ECHO }, cli: [shell("echo", 'echo "$1"')] });
    for (const target of ["acp:echo", "cli:echo"]) {
      const one = await send(target, "one", { context: "c" });
      if (target === "acp:echo") await core.stop(me, one.id);
      const two = await send(target, "two", { context: "c" });
      assert.ok(!two.id.startsWith(one.id));
      assert.deepEqual([one.metadata.paihuo.note, two.metadata.paihuo.note, two.contextId], [undefined, FORGETS, "c"]);
    }
    const three = await send("acp:echo", "three", { context: "c" });
    assert.deepEqual([three.id.endsWith(".2"), three.metadata.paihuo.note, wordsOf(three)], [true, undefined, "2: three\nRESULT: three"]);
    // An archived one is over too.
    await core.archive(me, three.metadata.paihuo.sid);
    assert.equal((await send("acp:echo", "four", { context: "c" })).metadata.paihuo.note, FORGETS);
    assert.deepEqual(await refused(sent("acp:echo", "x", { task: three.id })), [-32004, "The task is finished; send without taskId to continue context c"]);
  });

  test("has one task at a time", async (t) => {
    const { send, sent, refused, list, core } = await offered(t, { acp: { hangs: HANGS, slow: `sleep 0.3; ${ECHO}` }, cli: [shell("sleeps", SLEEPS)] });
    for (const target of ["acp:hangs", "cli:sleeps"]) {
      const { id } = await send(target, "x", { context: "c", atOnce: true });
      assert.deepEqual(await refused(sent(target, "y", { context: "c" })), [-32004, `A task is still running in this context: ${id}`]);
      assert.deepEqual(await refused(sent(target, "y", { task: id })), [-32004, "The task is still running"]);
      assert.equal((await list(target)).length, 1);
      await core.stop(me, id);
    }
    const both = await Promise.all(["one", "two"].map((text) => sent("acp:slow", text, { context: "c" })));
    // Which of them is the first depends on how fast the disk is.
    assert.deepEqual(both.flatMap(({ error }) => error?.message ?? []), ["Another message in this context is being started"]);
    assert.equal((await list("acp:slow")).length, 1);
    // The same context of another agent is another conversation, also at the same moment.
    const others = await Promise.all(["acp:slow", "acp:hangs"].map((target) => sent(target, "x", { context: "d", atOnce: true })));
    assert.deepEqual(others.map(({ result }) => result?.task?.contextId), ["d", "d"]);
  });

  test("does not take a message of somebody else for its own", async (t) => {
    const { send, sent, task, core } = await offered(t, { acp: { echo: ECHO }, cli: [talker("ours", 'echo "$3"')] });
    for (const target of ["acp:echo", "cli:ours"]) {
      const { id: sid } = await send(target, "first", { context: "c" });
      for (let n = 0; n < 12; n += 1) {
        // Each time at another moment. How often it is the first depends on the computer.
        const other = new Promise((resolve) => setTimeout(resolve, 2 * n)).then(() => core.send(me, { sid, text: "native" }));
        const [heard, native] = await Promise.all([sent(target, `mine ${n}`, { context: "c" }), other]);
        if (heard.result?.task === undefined) assert.deepEqual([heard.error?.code, native.status], [-32004, 200], JSON.stringify(heard));
        else {
          assert.match(wordsOf(heard.result.task) ?? "", new RegExp(`mine ${n}`));
          assert.deepEqual(await task(target, heard.result.task.id), heard.result.task);
        }
        assert.equal((await core.wait(me, { sid, timeout: 20 })).body["timed_out"], false);
      }
    }
  });
});

describe("a cancel", () => {
  test("ends the task that runs, and whoever waits for it is told", async (t) => {
    const { sent, send, rpc, list, task, refused, core } = await offered(t, { acp: { hangs: HANGS }, cli: [shell("sleeps", SLEEPS)] });
    for (const [target, words] of [["acp:hangs", "on it"], ["cli:sleeps", "started"]] as const) {
      const waits = sent(target, "x", { context: "c" });
      await until("the task runs", async () => (await list(target)).length === 1);
      const [{ id } = assert.fail()] = await list(target);
      await until("it has said something", async () => String((await core.show(me, { sid: id, limit: 1, offset: 0, extract: "" })).body["stdout"]).includes(words));
      const { result } = await rpc(target, "CancelTask", { id });
      assert.deepEqual([result, brief(result as Told)], [await task(target, id), ["CANCELED", `The task was canceled.\n\n${words}`]]);
      assert.deepEqual((await waits).result?.task, result);
      assert.deepEqual(await refused(rpc(target, "CancelTask", { id })), [-32002, "The task is already canceled"]);
      assert.equal((await send(target, "y", { context: "c", atOnce: true })).metadata.paihuo.note, FORGETS);
    }
  });

  test("does not hit the task after it", async (t) => {
    const { send, rpc, refused, task } = await offered(t, { acp: { later: HANGS_LATER } });
    const one = await send("acp:later", "x", { context: "c" });
    const two = await send("acp:later", "y", { context: "c", atOnce: true });
    assert.deepEqual(await refused(rpc("acp:later", "tasks/cancel", { id: one.id })), [-32002, "The task is already completed"]);
    assert.equal(stateOf(await task("acp:later", two.id)), "WORKING");
    // Of two at once, the second one ends the same task, or hears that this is done.
    const both = await Promise.all([1, 2].map(() => rpc("acp:later", "CancelTask", { id: two.id })));
    const told = both.map(({ result, error }) => (error === undefined ? stateOf(result as Told) : error.message));
    assert.ok(told.includes("CANCELED") && told.every((words) => ["CANCELED", "The task is already canceled"].includes(words)), told.join());
    assert.deepEqual(await task("acp:later", one.id), one);
  });

  test("that comes too late changes nothing, whenever it comes", async (t) => {
    const { send, rpc, task, over } = await offered(t, { acp: { echo: ECHO }, cli: [shell("echo", 'echo "$1"')] });
    const seen = new Set<string>();
    for (const target of ["acp:echo", "cli:echo"]) {
      for (let n = 0; n < 12; n += 1) {
        const { id } = await send(target, "x", { atOnce: true });
        for (let step = 0; step < n; step += 1) await new Promise((resolve) => setTimeout(resolve, 1));
        const { result, error } = await rpc(target, "CancelTask", { id });
        const after = await over(target, id);
        if (error === undefined) assert.deepEqual([result, stateOf(after)], [after, "CANCELED"]);
        else assert.deepEqual([error.code, stateOf(after)], [-32002, "COMPLETED"], error.message);
        seen.add(stateOf(after));
        assert.deepEqual(await task(target, id), after);
      }
    }
    assert.ok(seen.size > 0);
  });
});

test("the options of a start count here too", async (t) => {
  const { send, core, folder, sent, refused } = await offered(t, { acp: { echo: ECHO }, cli: [shell("where", 'echo "$PWD $1"')] });
  const task = await send("cli:where", "do it", { extra: { report: true, run: " nightly \ud83d", folder: null } });
  assert.match(wordsOf(task) ?? "", /\/workspace do it\n\n.*RESULT: </);
  const { body } = await core.wait(me, { run: "nightly \ufffd", timeout: 1, summary: null });
  assert.deepEqual((body["sessions"] as { sid: string }[]).map(({ sid }) => sid), [task.id]);
  for (const target of ["acp:echo", "cli:where"]) {
    const [code, message] = await refused(sent(target, "x", { extra: { folder } })); // That of paihuo itself.
    assert.equal(code, -32602);
    assert.match(message, /^Invalid params: metadata\.paihuo\.folder \S/);
  }
});

test("a start that fails makes no task, and the context is free again", async (t) => {
  const { sent, refused, list, send, folder } = await offered(t, { acp: { crash: 'hear; echo "no licence" >&2; exit 3', echo: ECHO } });
  for (let n = 0; n < 2; n += 1) {
    const [code, message] = await refused(sent("acp:crash", "x", { context: "c" }));
    assert.equal(code, -32603);
    assert.match(message, /^acp start failed: .*exit code 3.*no licence$/);
  }
  assert.deepEqual(await list("acp:crash"), []);
  // Its words may be long, and have many lines.
  writeSpeakers(folder, { crash: 'n=0; while [ $n -lt 99 ]; do echo "line $n" >&2; n=$((n+1)); done; exit 3', echo: ECHO });
  const [, long] = await refused(sent("acp:crash", "x"));
  assert.ok(long.length === 300 && !long.includes("\n"), long);
  assert.equal(stateOf(await send("acp:echo", "x", { context: "c" })), "COMPLETED");
});

test("sessions of these clients make room when they are idle, and others do not", async (t) => {
  const { send, core, sent, refused, task } = await offered(t, { acp: { echo: ECHO } });
  const tasks: Told[] = [];
  for (let n = 0; n < 6; n += 1) tasks.push(await send("acp:echo", `${n}`));
  for (const one of tasks) assert.deepEqual(await task("acp:echo", one.id), one);
  const native = async (): Promise<string> => {
    const { status, body } = await core.start(me, { target: "acp:echo", text: "x", report: false, run: null, folder: null, model: null, effort: null });
    assert.equal(status, 200);
    await core.wait(me, { sid: String(body["sid"]), timeout: 5 });
    return String(body["sid"]);
  };
  for (let n = 0; n < 4; n += 1) await native();
  assert.deepEqual(await refused(sent("acp:echo", "x")), [-32603, "acp concurrency limit"]);
});

test("a client that leaves does not end its task, and nobody waits for it any more", async (t) => {
  const { sent, list, over, said } = await offered(t, { acp: { slow: `sleep 0.2; ${ECHO}` }, cli: [shell("slow", "sleep 0.4; echo done")] });
  for (const [target, ms] of [["acp:slow", 20], ["cli:slow", 150]] as const) {
    const gone = new AbortController();
    const waits = sent(target, "x", { gone: gone.signal }).then(() => null, (error: unknown) => error);
    await new Promise((resolve) => setTimeout(resolve, ms));
    const why = new Error("the client has gone");
    gone.abort(why);
    assert.equal(await waits, why);
    await until("the task is there", async () => (await list(target)).length === 1);
    assert.equal(stateOf(await over(target, (await list(target))[0]?.id ?? "")), "COMPLETED");
  }
  assert.deepEqual(said, []); // It is no mistake of ours.
});

test("the end of paihuo ends the tasks, and whoever waits is told", async (t) => {
  const { core, sent, list, refused } = await offered(t, { acp: { hangs: HANGS }, cli: [shell("sleeps", SLEEPS)] });
  const targets = ["acp:hangs", "cli:sleeps"];
  const waits = targets.map((target) => sent(target, "x"));
  for (const target of targets) await until("the task runs", async () => (await list(target)).length === 1);
  await core.stopAgents();
  for (const heard of await Promise.all(waits)) {
    const task = heard.result?.task ?? assert.fail(JSON.stringify(heard));
    assert.deepEqual([stateOf(task), wordsOf(task)?.split("\n")[0]], ["FAILED", "FAIL paihuo stopped"]);
  }
  for (const target of targets) assert.deepEqual(await refused(sent(target, "x")), [-32603, "paihuo is stopping"]);
  core.giveUp();
  assert.equal((await list("acp:hangs")).length, 1); // As long as there are answers under way.
});

test("before the sessions are read, a question waits; if paihuo ends then, it is told so", async (t) => {
  const { folder, say } = installation(t, {});
  writeTargets(folder, [shell("echo", "echo x")]);
  const core = await Core.prepare({ folder, home: folder, keepDays: 0, clock: systemClock, say });
  t.after(() => core.end());
  const body = '{"jsonrpc": "2.0", "id": 5, "method": "ListTasks"}';
  const { later } = await routesOf(core)(request("POST", "/a2a/cli:echo", { body }));
  core.giveUp();
  assert.equal(await later, '{"jsonrpc": "2.0", "id": 5, "error": {"code": -32603, "message": "paihuo is stopping"}}');
});

test("a full disk begins no task, and hides none that is over", async (t) => {
  let isFull = false;
  const disk = async (path: string, text: string): Promise<void> => (isFull ? Promise.reject(full()) : replaceFile(path, text));
  const { send, sent, refused, task, list } = await offered(t, { acp: { echo: ECHO, slow: `open; sleep 0.4; say "RESULT: done"; over; hear` }, cli: [talker("ours", 'echo "$3"')], disk });
  for (const target of ["acp:echo", "cli:ours"]) {
    isFull = false;
    const one = await send(target, "one", { context: "c" });
    isFull = true;
    for (let n = 0; n < 2; n += 1) assert.deepEqual(await refused(sent(target, "two", { context: "c" })), [-32603, "Internal error"]);
    assert.deepEqual([await task(target, one.id), (await list(target)).length], [one, 1]);
    isFull = false;
    const two = await send(target, "two", { context: "c" });
    assert.deepEqual([two.id, await task(target, one.id)], [`${one.id}.2`, one]);
  }
  const waits = sent("acp:slow", "x");
  await until("it runs", async () => (await list("acp:slow")).length === 1);
  isFull = true;
  const over = (await waits).result?.task ?? assert.fail();
  assert.deepEqual(brief(over), ["COMPLETED", "RESULT: done"]); // It is written as soon as there is room.
  isFull = false;
});

test("what comes after the end of a task is no part of it", async (t) => {
  const { send, task, folder, log } = await offered(t, { cli: [shell("leaves", 'echo "the answer"; (while [ ! -e gate ]; do sleep 0.02; done; echo "server ready") &')], acp: { echo: ECHO } });
  const one = await send("cli:leaves", "x");
  assert.deepEqual(brief(one), ["COMPLETED", "the answer"]);
  writeFileSync(join(folder, "workspace/gate"), "");
  await until("the late words", () => readFileSync(log(`${one.id}.md`), "utf8").includes("ready"));
  assert.deepEqual(await task("cli:leaves", one.id), one);
});

test("a task whose session is removed while somebody waits for it is not found any more", async (t) => {
  const { rpc, refused, send, core } = await offered(t, { cli: [shell("echo", 'echo "$1"')] });
  const { id } = await send("cli:echo", "x");
  assert.equal((await core.archive(me, id)).status, 200);
  assert.deepEqual((await rpc("cli:echo", "ListTasks")).result?.tasks, []);
  assert.equal((await rpc("cli:echo", "GetTask", { id })).result?.id, id); // Only from the list.
  assert.deepEqual(await refused(rpc("cli:echo", "GetTask", { id: `${id}.2` })), [-32001, "Task not found"]);
});

/** The tasks of one session in the context "c", with an agent that does what the test says. */
function pretended(place: Installation, store: Store, runner: object, logs = new Logs(place.folder), queue = new Queue()): ClientTasks {
  return new ClientTasks({ store, logs, queue, clock: place.clock, ending: new AbortController().signal, acp: runner as Acp, cli: {} as Cli, control: new ControlPlane() });
}
const turnOf = (state: string) => ({ state, result: "", changed: "2026-12-24T01:02:03.000Z" });
const talk = (...states: string[]) => ({ target: "acp:x", kind: "acp", activity: "done", expired: false, inbound: { context: "c", turns: states.map(turnOf) } });
const asked = { target: "acp:x", text: "x", report: false, run: null, folder: null, context: "c", task: null, isWaiting: false };

test("what becomes of a message depends on why its agent does not take it", async (t) => {
  const place = installation(t, { sessions: { "acp-1": talk("completed") } });
  const store = await Store.open(place.registry, place);
  const begun: unknown[] = [];
  let answer: Answer = { status: 0, body: {} };
  const start = async ({ inbound }: { inbound: unknown }): Promise<Answer> => (begun.push(inbound), { status: 200, body: { sid: "acp-2" } });
  const tasks = pretended(place, store, { send: async () => answer, start });
  const refused = async (status: number, body: Answer["body"]): Promise<unknown> => {
    answer = { status, body };
    return tasks.send(me, asked).then(() => "a task", (error: A2aError) => [error.reason, error.message]);
  };
  // It would forget everything in a new session, so these are told.
  assert.deepEqual(await refused(429, { error: "acp concurrency limit" }), ["INTERNAL_ERROR", "acp concurrency limit"]);
  assert.deepEqual(await refused(502, { error: "acp reopen failed", stderr: " no\n licence " }), ["INTERNAL_ERROR", "acp reopen failed: no licence"]);
  assert.deepEqual(await refused(503, { error: "paihuo is stopping" }), ["INTERNAL_ERROR", "paihuo is stopping"]);
  assert.deepEqual(await refused(409, { error: "it still runs since a crash" }), ["UNSUPPORTED_OPERATION", "it still runs since a crash"]);
  assert.deepEqual(begun, []);
  for (const status of [400, 404, 410]) assert.deepEqual(await refused(status, { error: "x" }), ["TASK_NOT_FOUND", "Task not found"]); // The new one is not there.
  assert.deepEqual(begun, Array(3).fill({ context: "c", note: FORGETS }));
  // Somebody has gone on with it at this very moment.
  store.change("acp-1", "begin", { inbound: entryOf(talk("completed", "working")).get("inbound") ?? null });
  assert.deepEqual(await refused(409, { error: "acp turn in progress" }), ["UNSUPPORTED_OPERATION", "A task is still running in this context: acp-1.2"]);
  await store.end();
});

test("a cancel tells what the task has come to in the meantime", async (t) => {
  for (const [after, ...expected] of [["completed", "The task is already completed"], ["failed", "The task is already failed"], ["canceled", "canceled", ""], ["working", "working", null]] as const) {
    const place = installation(t, { sessions: { "acp-1": talk("completed", "working") } });
    const store = await Store.open(place.registry, place);
    const stop = async (sid: string): Promise<unknown> => store.change(sid, "end", { inbound: entryOf(talk("completed", after)).get("inbound") ?? null });
    const found = await pretended(place, store, { stop }).cancel("acp:x", "acp-1.2").then(({ state, said }) => [state, said?.text ?? null], ({ message }: Error) => [message]);
    assert.deepEqual(found, expected); // Of one that runs nobody reads the words.
    await store.end();
  }
});

test("nobody is told what is not on the disk yet", async (t) => {
  const { store, disk, ...place } = await handStore(t, { sessions: { "acp-1": talk("working") } });
  const tasks = pretended(place, store, {});
  store.change("acp-1", "end", { inbound: entryOf(talk("completed")).get("inbound") ?? null });
  for (const ask of [() => tasks.get("acp:x", "acp-1"), () => tasks.list({ target: "acp:x", context: null, state: null, since: null, size: 1, after: null, withTexts: false })]) {
    let isTold = false;
    const told = ask().then(() => (isTold = true));
    await new Promise((resolve) => setTimeout(resolve, 30));
    assert.equal(isTold, false);
    await disk.end();
    await told;
    store.change("acp-1", "progress", { preview: String(Math.random()) });
  }
  await disk.end();
});

test("the words of a task are not lost if the next one begins while they are read", async (t) => {
  const place = installation(t, { sessions: { "acp-1": talk("completed") } }, { "acp-1.md": "one\n" });
  const [store, queue] = [await Store.open(place.registry, place), new Queue()];
  let next: Promise<unknown> | null = null;
  class Slow extends Logs {
    override async has(name: string): Promise<boolean> {
      const found = await super.has(name);
      if (next !== null) return found;
      next = queue.run("acp-1", () => this.keep("acp-1", 1)); // As at the begin of a turn.
      await new Promise((resolve) => setTimeout(resolve, 30));
      return found;
    }
  }
  const { said } = await pretended(place, store, {}, new Slow(place.folder), queue).get("acp:x", "acp-1");
  assert.deepEqual([said, await next], [{ text: "one", cut: false }, true]);
  await store.end();
});

test("whoever may not ask for everything gets nothing", async (t) => {
  const { core } = await offered(t, {});
  await assert.rejects(core.clientTasks({ hop: false, may: { inbox: "x" }, gone: me.gone }), /not allowed/);
});
