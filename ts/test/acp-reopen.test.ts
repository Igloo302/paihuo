/** Conversations that go on after the end of their agent: /send starts it again and lets it open them. */

import assert from "node:assert/strict";
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { archive } from "../src/core/archive.ts";
import type { Answer } from "../src/core/answer.ts";
import { endAllIn } from "../src/core/places.ts";
import { rowsOf } from "../src/core/session.ts";
import { HandClock } from "../src/os/clock.ts";
import { replaceFile } from "../src/os/files.ts";
import { lockLog } from "../src/os/lock.ts";
import { HANGS, acpRunner, acpVectors, passing, writeSpeakers } from "./acp-help.ts";
import type { AcpOptions, AcpRunner, Speaker, Speakers } from "./acp-help.ts";
import { cliVectors, nobody, plain } from "./cli-help.ts";
import { until } from "./help.ts";
import { full } from "./store-help.ts";

const { limits } = acpVectors;
const { SESSION_STAYS: STAYS, RUNS_ON } = cliVectors.words;
const FINE = { exit_code: 0, stdout: "", stderr: "" };
const refused = (status: number, error: string): Answer => ({ status, body: { error } });
const GONE = refused(410, "acp session expired");
const BUSY = refused(409, "acp turn in progress");
const RESUMES = '{"sessionCapabilities": {"resume": {}}}';
const LOADS = '{"loadSession": true}';
const BOTH = '{"loadSession": true, "sessionCapabilities": {"resume": {}}}';

/** An agent that counts its turns in a file, so that the next process knows them. `opens` is how it answers the call that opens an old conversation. */
function memory(can = RESUMES, opens = "result '{}'", more: Partial<Speaker> = {}): Speaker {
  const script = `
    here=\${0%/*}; echo $$ > "$here/agent"; hello '${can}'; hear; echo "$line" >> "$here/calls"
    case $line in *session/new*) result '{"sessionId": "c-1"}';; *) ${opens};; esac
    while hear; do
      case $line in *session/cancel*) id=$mine; over cancelled; continue;; esac
      mine=$id; echo . >> "$here/turns"
      case $line in
        *hang*) say "on it"; continue;;
        *die*) echo "it broke" >&2; exit 9;;
        *leave*) over; exit 0;;
        *quiet*) over; continue;;
      esac
      say "RESULT: $(grep -c . "$here/turns") turns"; over
    done`;
  return { script, ...more };
}

async function begun(t: TestContext, speakers: Speakers, options: AcpOptions = {}) {
  const place = await acpRunner(t, speakers, options);
  /** With a clock that a test moves, time goes on meanwhile. */
  const moving = <T>(work: Promise<T>): Promise<T> => (options.clock instanceof HandClock ? passing(options.clock, work, options.speed) : work);
  const calls = (): { readonly method: string; readonly params: Record<string, unknown> }[] => {
    const text = existsSync(join(place.folder, "calls")) ? readFileSync(join(place.folder, "calls"), "utf8") : "";
    return text.split("\n").filter(Boolean).map((line) => JSON.parse(line));
  };
  /** A session whose agent has ended, with one turn. */
  const ended = async (name = "both", more: { readonly folder?: string; readonly run?: string } = {}): Promise<string> => {
    rmSync(join(place.folder, "turns"), { force: true });
    const sid = await place.start(name, "one", more);
    await place.over(sid);
    await moving(place.acp.stop(sid));
    return sid;
  };
  /** Sends a message and returns what has come of it. */
  const turn = async (sid: string, text = "x"): Promise<unknown> => {
    assert.deepEqual(await moving(place.acp.send(sid, text)), { status: 200, body: { ...FINE, sid } });
    return (await place.over(sid))["result"];
  };
  /** What a refusal has to leave as it was. */
  const kept = (sid: string): string => JSON.stringify([plain(place.store.get(sid)), place.said(sid)]);
  return { ...place, calls, ended, turn, kept, moving };
}

const isOnIt = (place: Pick<AcpRunner, "log" | "said">, sid: string): Promise<void> => {
  return until("it is on it", () => existsSync(place.log(`${sid}.md`)) && place.said(sid).includes("on it"));
};

describe("a conversation goes on", () => {
  test("whatever has ended its agent", async (t) => {
    const place = await begun(t, { both: memory(BOTH) });
    const { acp, turn, field, start, over, left } = place;
    const sid = await start("both", "one");
    assert.deepEqual([(await over(sid))["result"], field(sid, "session"), field(sid, "reopened")], ["1 turns", "c-1", 0]);
    assert.equal(await turn(sid), "2 turns"); // In the same process.
    assert.deepEqual(await acp.stop(sid), { status: 200, body: { ...FINE, note: STAYS } });
    assert.deepEqual([field(sid, "activity"), await turn(sid), field(sid, "reopened")], ["done", "3 turns", 1]);
    assert.equal(field(sid, "activity"), "waiting_for_input");
    assert.equal(await turn(sid, "die"), "FAIL acp process exited (exit code 9) it broke");
    assert.equal(field(sid, "process_exit_code"), 9);
    assert.deepEqual([await turn(sid), field(sid, "process_exit_code")], ["5 turns", null]);
    await acp.send(sid, "hang");
    await isOnIt(place, sid);
    assert.equal((await acp.stop(sid)).body["note"], STAYS);
    assert.deepEqual([field(sid, "result"), await turn(sid)], ["FAIL stopped", "7 turns"]);
    await turn(sid, "leave");
    assert.equal((await left(sid))["process_exit_code"], 0);
    assert.equal(await turn(sid), "9 turns");
    assert.deepEqual([field(sid, "reopened"), field(sid, "session")], [4, "c-1"]);
    assert.deepEqual(place.calls().map(({ method }) => method), ["session/new", ...Array(4).fill("session/resume")]);
    const params = { cwd: join(place.folder, "workspace"), mcpServers: [], sessionId: "c-1" };
    assert.deepEqual(place.calls()[1]?.params, params);
    await archive({ ...place.parts, cli: nobody, a2a: nobody, acp }, sid);
    assert.deepEqual([await acp.send(sid, "x"), await acp.stop(sid)], [GONE, { status: 200, body: FINE }]);
  });

  test("although something that the agent has left behind still holds its output open", async (t) => {
    const place = await begun(t, { both: memory(RESUMES, "result '{}'").script.replace("*leave*) over;", "*leave*) (nap) & echo $$ > \"$here/pid\"; over;") });
    const sid = await place.start("both", "leave");
    await place.over(sid);
    const pid = Number(readFileSync(join(place.folder, "pid"), "utf8"));
    await until("it has exited", () => {
      try {
        return !process.kill(pid, 0);
      } catch {
        return true;
      }
    });
    // For a second nobody can know whether more comes. A message must not go to an agent that is not there.
    assert.equal(await place.turn(sid), "2 turns");
    assert.equal(place.field(sid, "reopened"), 1);
  });

  test("although nobody has been told yet that its agent is gone", async (t) => {
    const place = await begun(t, { both: memory() });
    const sid = await place.start("both", "one");
    await place.over(sid);
    process.kill(Number(readFileSync(join(place.folder, "agent"), "utf8")), "SIGKILL");
    Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 300); // Node tells of nothing meanwhile.
    assert.equal(await place.turn(sid), "2 turns");
    assert.equal(place.field(sid, "reopened"), 1);
  });

  test("in the way that the agent knows", async (t) => {
    const place = await begun(t, {
      loads: memory(LOADS),
      falls: memory(BOTH, `error -32601 "no such method"; hear; echo "$line" >> ../calls; result '{}'`),
      forgets: memory("{}"),
      boasts: memory(RESUMES, 'error -32601 "no such method"'),
    });
    assert.equal(await place.turn(await place.ended("loads")), "2 turns");
    assert.equal(await place.turn(await place.ended("falls")), "2 turns");
    assert.deepEqual(place.calls().map(({ method }) => method.slice("session/".length)), ["new", "load", "new", "resume", "load"]);
    const forgets = await place.ended("forgets");
    assert.deepEqual([place.field(forgets, "session"), place.field(forgets, "reopened")], [undefined, undefined]);
    for (const sid of [forgets, await place.ended("boasts")]) {
      const before = place.kept(sid);
      assert.deepEqual(await place.acp.send(sid, "x"), GONE);
      assert.deepEqual([place.kept(sid), place.acp.runs(sid)], [before, false]);
    }
  });

  test("under the target and in the folder of the session, as they are now", async (t) => {
    const place = await begun(t, { both: memory() }, { roots: ["/"] });
    const app = join(place.folder, "workspace", "app");
    mkdirSync(app, { recursive: true });
    const sid = await place.ended("both", { folder: app });
    writeSpeakers(place.folder, { both: { ...memory(), permission: "readonly" } });
    assert.equal(await place.turn(sid), "2 turns");
    assert.deepEqual([place.calls().at(-1)?.params["cwd"], place.field(sid, "permission")], [app, "readonly"]);
    await place.acp.stop(sid);
    writeSpeakers(place.folder, {});
    const before = place.kept(sid);
    assert.deepEqual(await place.acp.send(sid, "x"), refused(410, "acp target is gone"));
    assert.deepEqual(await place.acp.stop(sid), { status: 200, body: FINE });
    writeSpeakers(place.folder, { both: memory() });
    rmSync(app, { recursive: true });
    assert.deepEqual(await place.acp.send(sid, "x"), refused(400, "folder must be an existing directory"));
    assert.deepEqual([place.kept(sid), place.calls().length], [before, 2]);
  });

  test("for an A2A client too, and each of its turns keeps its log", async (t) => {
    const place = await begun(t, { both: memory() }, { most: 1 });
    const sid = await place.ended();
    const turnOf = (state: string) => new Map([["state", state], ["result", "1 turns"], ["changed", "2026-12-24T01:02:03.000Z"]]);
    place.store.change(sid, "progress", { inbound: new Map([["turns", [turnOf("completed")]]]) });
    assert.equal(await place.turn(sid), "2 turns");
    assert.deepEqual([place.said(`${sid}.1`), place.said(sid)], ["RESULT: 1 turns", "RESULT: 2 turns"]);
    const { turns } = plain(place.field(sid, "inbound")) as { turns: { state: string }[] };
    assert.deepEqual(turns.map(({ state }) => state), ["completed", "completed"]);
  });
});

describe("what an agent still says of the old conversation", () => {
  /** So much slower our clock is than that of the agent: else a pause of a slow computer would count as the end. */
  const SLOW = 0.25;
  /** It repeats everything, asks for something, leaves a tool open, and goes on after its answer. */
  const REPLAYS = `mine=$id; say "RESULT: replayed\\\\n"; update '"tool_call", "toolCallId": "old", "status": "pending"'
    send '{"id": "q", "method": "session/request_permission", "params": {"options": [{"kind": "allow_once", "optionId": "yes"}]}}'; hear; echo "$line" > ../permission
    id=$mine; result '{}'; for n in 1 2 3 4 5; do sleep 0.05; say "RESULT: late\\\\n"; done`;

  test("does not get into the next turn", async (t) => {
    const place = await begun(t, { loads: memory(LOADS, REPLAYS) }, { clock: new HandClock(), speed: SLOW });
    const sid = await place.ended("loads");
    assert.equal(await place.turn(sid, "quiet"), null);
    assert.equal(place.said(sid), "");
    assert.match(readFileSync(join(place.folder, "permission"), "utf8"), /"cancelled"/); // Nobody has asked for anything yet.
    await place.moving(place.acp.stop(sid));
    assert.deepEqual([await place.turn(sid), place.said(sid)], ["3 turns", "RESULT: 3 turns"]);
  });

  test("a tool in it does not count as running", async (t) => {
    const clock = new HandClock();
    const place = await begun(t, { loads: memory(LOADS, REPLAYS) }, { clock });
    const sid = await place.start("loads", "one");
    await place.over(sid);
    await passing(clock, place.acp.stop(sid));
    assert.equal((await passing(clock, place.acp.send(sid, "hang"), SLOW)).status, 200);
    await isOnIt(place, sid);
    await clock.advance(limits.ACP_TURN_SILENCE_SEC * 1000 + 100);
    assert.equal((await place.over(sid))["result"], "FAIL acp turn silence timeout");
  });
});

describe("one that cannot be opened", () => {
  test("says why, and all of its last turn stays as it was", async (t) => {
    const fails = (opens: string): Speakers => ({ both: memory(BOTH, opens) });
    const place = await begun(t, fails("result '{}'"));
    const sid = await place.ended();
    const before = place.kept(sid);
    for (const [speakers, status, words] of [
      [fails('error -32603 "no credit left"'), 502, "acp error -32603: no credit left"],
      [fails('echo "cannot open the store" >&2; exit 5'), 502, "acp process exited (exit code 5)\ncannot open the store"],
      [fails("result '{}'; echo x >&2; exit 5"), 502, "acp process exited (exit code 5)\nx"],
      [{ both: "exit 1" }, 502, "acp process exited (exit code 1)"],
      // The same words in answer to the first question do not mean that it is lost.
      [{ both: 'hear; error -32002 "update me"; nap' }, 502, "acp error -32002: update me"],
      [fails('error -32002 "not found"'), 410, null], [fails('error -32602 "unknown session"'), 410, null],
      [{ both: memory("{}") }, 410, null],
    ] as const) {
      writeSpeakers(place.folder, speakers);
      const body = { error: "acp reopen failed", stderr: words, exit_code: 1, stdout: "" };
      assert.deepEqual(await place.acp.send(sid, "x"), status === 410 ? GONE : { status, body });
      assert.deepEqual([place.kept(sid), place.acp.runs(sid), place.store.isRunning(sid)], [before, false, false]);
    }
    assert.equal(place.calls().filter(({ method }) => method === "session/load").length, 0); // The other way is not for an error.
    writeSpeakers(place.folder, { both: memory(BOTH) });
    assert.equal(await place.turn(sid), "2 turns");
  });

  test("in time", async (t) => {
    const clock = new HandClock();
    const place = await begun(t, { mute: memory(RESUMES, "nap") }, { clock });
    const sid = await place.start("mute", "one");
    await place.over(sid);
    await passing(clock, place.acp.stop(sid));
    const sent = place.acp.send(sid, "x");
    await passing(clock, until("it was asked", () => place.calls().length > 1));
    await clock.advance((limits.ACP_REOPEN_SEC - 2) * 1000);
    assert.equal(place.acp.runs(sid), true);
    await clock.advance(2000);
    assert.deepEqual((await passing(clock, sent)).body["stderr"], "session/resume timed out");
  });

  test("has no place", async (t) => {
    const place = await begun(t, { both: memory(), hangs: HANGS }, { most: 1 });
    const sid = await place.ended();
    const other = await place.start("hangs");
    assert.deepEqual(await place.acp.send(sid, "x"), refused(429, "acp concurrency limit"));
    await place.acp.stop(other);
    assert.equal(await place.turn(sid), "2 turns");
  });

  test("a full disk does not lose the log", async (t) => {
    let isFull = false;
    const disk = async (path: string, text: string): Promise<void> => {
      if (isFull) throw full();
      await replaceFile(path, text);
    };
    const place = await begun(t, { both: memory() }, { disk });
    const sid = await place.ended();
    const before = place.kept(sid);
    isFull = true;
    await assert.rejects(place.acp.send(sid, "x"), { code: "ENOSPC" });
    assert.deepEqual([place.kept(sid), place.acp.runs(sid)], [before, false]);
    isFull = false;
    assert.equal(await place.turn(sid), "2 turns");
  });
});

describe("while it is being opened", () => {
  /** Until the test lets it. */
  const SLOW = "echo x > ../opening; while [ ! -e ../go ]; do sleep 0.02; done; result '{}'";

  async function opening(t: TestContext) {
    const place = await begun(t, { both: memory(RESUMES, SLOW) });
    const sid = await place.ended("both", { run: "r" });
    const before = place.kept(sid);
    const sent = place.acp.send(sid, "two");
    await until("the agent is asked", () => existsSync(join(place.folder, "opening")));
    return { ...place, sid, before, sent, go: () => writeFileSync(join(place.folder, "go"), "") };
  }

  test("it counts as running, takes no other message, and is no old session", async (t) => {
    const { acp, sid, before, sent, go, store, kept, over } = await opening(t);
    assert.deepEqual(await acp.send(sid, "x"), BUSY);
    const [row] = rowsOf(store);
    assert.deepEqual([row?.["activity"], row?.["result"], store.isRunning(sid), kept(sid)], ["processing", "", true, before]);
    go();
    assert.equal((await sent).status, 200);
    assert.equal((await over(sid))["result"], "2 turns");
  });

  test("a stop leaves everything as it was", async (t) => {
    const { acp, sid, before, sent, store, kept, turn, go } = await opening(t);
    let news = 0;
    store.on((change) => (news += change.sid === sid ? 1 : 0));
    assert.deepEqual(await acp.stop(sid), { status: 200, body: { ...FINE, note: STAYS } });
    assert.deepEqual([await sent, kept(sid), store.isRunning(sid)], [refused(409, "acp session was stopped"), before, false]);
    assert.ok(news > 0); // Whoever waits for it has to look again.
    go();
    assert.equal(await turn(sid), "2 turns");
  });

  test("a stop counts also if the agent has just opened it, and does not want to end", async (t) => {
    const place = await begun(t, { both: memory() });
    const sid = await place.ended();
    const before = place.kept(sid);
    writeSpeakers(place.folder, { both: memory(RESUMES, "trap '' TERM; result '{}'; echo x > ../opened; nap") });
    const sent = place.acp.send(sid, "x");
    await until("it is open", () => existsSync(join(place.folder, "opened"))); // Now the agent has to be quiet for a moment.
    assert.equal((await place.acp.stop(sid)).status, 200);
    assert.deepEqual([await sent, place.kept(sid)], [refused(409, "acp session was stopped"), before]);
  });

  test("a stop that comes before it ends it, too", async (t) => {
    const place = await begun(t, { both: memory() });
    const sid = await place.ended();
    const { promise, resolve } = Promise.withResolvers<void>();
    void place.parts.queue.run(sid, () => promise); // Somebody else has the session at this moment.
    const stop = place.acp.stop(sid); // It finds no process, and waits for its turn.
    await until("nobody has asked for the lock any more", async () => !(await place.acp.runsOn(sid, place.store.get(sid))));
    const sent = place.acp.send(sid, "x");
    await until("the message has a place", () => place.acp.runs(sid));
    resolve();
    assert.deepEqual([(await stop).status, await sent, place.acp.runs(sid)], [200, refused(409, "acp session was stopped"), false]);
  });

  test("an archive is its end", async (t) => {
    const { acp, sid, sent, parts, field } = await opening(t);
    assert.equal((await archive({ ...parts, cli: nobody, a2a: nobody, acp }, sid)).status, 200);
    assert.deepEqual([await sent, field(sid, "result"), field(sid, "archived")], [GONE, "1 turns", true]);
  });

  test("the end of paihuo is told, and changes nothing", async (t) => {
    const { sid, before, sent, parts, kept } = await opening(t);
    await endAllIn(parts.places, "paihuo stopped");
    assert.deepEqual([await sent, kept(sid)], [refused(503, "paihuo is stopping"), before]);
  });
});

describe("messages at an odd moment", () => {
  test("of several at once only one wins", async (t) => {
    const place = await begun(t, { both: memory() });
    const sid = await place.ended();
    const answers = await Promise.all(Array.from({ length: 4 }, () => place.acp.send(sid, "x")));
    assert.deepEqual(answers.map(({ status }) => status).toSorted(), [200, 409, 409, 409]);
    assert.deepEqual(answers.find(({ status }) => status === 409), BUSY);
    assert.equal((await place.over(sid))["result"], "2 turns");
  });

  test("one that comes during a stop goes on after it", async (t) => {
    const place = await begun(t, { both: memory(RESUMES, "result '{}'", { timeout: 60 }) });
    const sid = await place.start("both", "hang");
    await isOnIt(place, sid);
    const stop = place.acp.stop(sid);
    assert.equal(await place.turn(sid), "2 turns");
    assert.equal((await stop).body["note"], STAYS);
    assert.equal(place.field(sid, "activity"), "waiting_for_input");
  });

  test("one to a session that gives way waits for the end of its agent", async (t) => {
    // It needs a moment for that, and nobody may open the conversation before.
    const looks = "[ -e ../ended ] && echo yes > ../seen; result '{}'";
    const both = `trap 'touch ../asked; sleep 0.3; touch ../ended; exit' TERM; ${memory(RESUMES, looks).script}`;
    const place = await begun(t, { both, hangs: HANGS }, { most: 1 });
    const sid = await place.start("both", "one");
    await place.over(sid);
    const other = place.start("hangs");
    await until("it has to end", () => existsSync(join(place.folder, "asked")));
    assert.deepEqual(await place.acp.send(sid, "x"), refused(429, "acp concurrency limit")); // Not 409: no turn of it runs.
    assert.ok(existsSync(join(place.folder, "ended")));
    await place.acp.stop(await other);
    assert.equal(await place.turn(sid), "2 turns");
    assert.ok(existsSync(join(place.folder, "seen")));
  });

  test("one to a session that the clean-up has just taken finds nothing", async (t) => {
    const place = await begun(t, { both: memory() });
    const sid = await place.ended();
    const { store, queue, places } = place.parts;
    const calls = place.calls().length;
    const marked = queue.run(sid, () => store.record(sid, "expire", { removed: true }));
    assert.deepEqual(await place.acp.send(sid, "x"), refused(404, "sid not found"));
    await marked;
    store.remove(new Set([sid]));
    assert.deepEqual([place.calls().length, places.all()], [calls, []]);
  });
});

describe("after a crash of paihuo", () => {
  test("an agent that still runs comes first, but nobody waits longer than ten seconds for it", async (t) => {
    const clock = new HandClock();
    const old = { kind: "acp", target: "acp:both", session: "c-1", activity: "failed", result: "FAIL paihuo restarted", expired: true, settled: true, reopened: 2 };
    const place = await begun(t, { both: memory() }, { clock, registry: { sessions: { "acp-1": old, "acp-2": { ...old, session: "" } } } });
    writeFileSync(place.log("acp-1.md"), "half of it");
    const locks = await Promise.all([lockLog(place.log("acp-1.stderr.log")), lockLog(place.log("acp-2.stderr.log"))]);
    const before = clock.now();
    for (const asked of [place.acp.send("acp-1", "x"), place.acp.stop("acp-1")]) {
      assert.deepEqual(await passing(clock, asked, 10), refused(409, RUNS_ON)); // Nobody may think that it has been stopped.
    }
    assert.ok(clock.now() - before >= limits.ACP_LEAVE_SEC * 1000 && clock.now() - before < 100_000);
    const archived = passing(clock, archive({ ...place.parts, cli: nobody, a2a: nobody, acp: place.acp }, "acp-1"), 10);
    assert.deepEqual(await archived, { status: 200, body: { ...FINE, note: RUNS_ON } });
    // One that cannot go on anyway answers at once.
    assert.deepEqual([await place.acp.send("acp-2", "x"), await place.acp.stop("acp-2")], [GONE, { status: 200, body: FINE }]);
    for (const lock of locks) await lock?.release();
  });

  test("it may need a moment to end, and then the message goes on", async (t) => {
    const old = { kind: "acp", target: "acp:both", session: "c-1", activity: "done", result: "fine", expired: true, settled: true, reopened: 2 };
    const place = await begun(t, { both: memory() }, { registry: { sessions: { "acp-1": old } } });
    const lock = await lockLog(place.log("acp-1.stderr.log"));
    const sent = place.acp.send("acp-1", "x");
    await new Promise((resolve) => setTimeout(resolve, 100));
    assert.equal(place.calls().length, 0);
    await lock?.release();
    assert.equal((await sent).status, 200);
    assert.deepEqual([(await place.over("acp-1"))["result"], place.field("acp-1", "reopened")], ["1 turns", 3]);
  });

  test("a target of another kind is gone", async (t) => {
    const old = { kind: "acp", session: "c-1", activity: "done", expired: true, settled: true };
    const sessions = { "acp-2": { ...old, target: "other:plain" }, "acp-3": { ...old, multi_turn: false } };
    const place = await begun(t, {}, { registry: { sessions } });
    assert.deepEqual(await place.acp.send("acp-2", "x"), refused(410, "acp target is gone"));
    assert.deepEqual(await place.acp.send("acp-3", "x"), refused(400, "acp session cannot send"));
    for (const sid of Object.keys(sessions)) assert.deepEqual(await place.acp.stop(sid), { status: 200, body: FINE });
  });
});
