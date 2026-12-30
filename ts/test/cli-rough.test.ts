/** What must not happen to a turn, whatever comes at whatever moment: lost, stuck, or left behind. */

import assert from "node:assert/strict";
import { existsSync, readFileSync, unlinkSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import type { Answer, Caller } from "../src/core/core.ts";
import { errorCode } from "../src/os/errors.ts";
import { replaceFile } from "../src/os/files.ts";
import { writeSpeakers } from "./acp-help.ts";
import { shell, talker, writeTargets } from "./cli-help.ts";
import { installation } from "./core-help.ts";
import { folder, until } from "./help.ts";
import { served } from "./http-help.ts";
import type { Raw, Server } from "./http-help.ts";
import { enable, writePlugin } from "./plugin-help.ts";
import { full } from "./store-help.ts";

const me: Caller = { hop: false, may: "all", gone: new AbortController().signal };
/** Each writes down its number, so that nobody can be left without being noticed. */
const MARK = "echo $$ >> ../pids";
const GOES_ON = "n=0; while [ $n -lt 300 ]; do sleep 0.1; n=$((n+1)); done";
/** An agent that stays, and opens old conversations. In each turn it does something with the prompt "$t". */
const stays = (does: string): string => `${MARK}; hello '{"sessionCapabilities": {"resume": {}}}'; hear
  case $line in *session/new*) result '{"sessionId": "c"}';; *) result '{}';; esac
  while hear; do case $line in *session/cancel*) exit;; esac; t=\${line#*'"text": "'}; t=\${t%%'"'*}; ${does}; done`;

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

function leftIn(place: string): number[] {
  const path = join(place, "pids");
  return existsSync(path) ? readFileSync(path, "utf8").split("\n").map(Number).filter((pid) => pid > 1 && alive(pid)) : [];
}

/** The sessions as they are on the disk. */
function sessionsIn(place: string): Record<string, { readonly activity: string; readonly result: string }> {
  return (JSON.parse(readFileSync(join(place, "registry.json"), "utf8")) as { sessions: ReturnType<typeof sessionsIn> }).sessions;
}

/** Always the same numbers for the same seed. */
function dice(seed: number): (sides: number) => number {
  let state = seed;
  return (sides) => {
    state = (state * 1_103_515_245 + 12_345) % 2_147_483_648;
    return Math.floor((state / 2_147_483_648) * sides);
  };
}

/** What may become of a turn that has not come to its own end. */
const ENDS = [
  ...["FAIL stopped", "FAIL paihuo stopped", "FAIL timeout after 1s", "FAIL acp turn hard timeout after 1s"],
  ...["half", "FAIL acp error 1: no", "FAIL acp process exited (exit code 7)"],
];

test("random requests and batches on the same sessions, and a disk that is full now and then", async (t) => {
  const place = installation(t, null);
  writeTargets(place.folder, [
    talker("quick", `${MARK}; echo "RESULT: $3"`),
    talker("hangs", `${MARK}; ${GOES_ON}`),
    talker("deaf", `trap '' INT TERM; ${MARK}; ${GOES_ON}`, { timeout: 1 }),
    shell("once", `${MARK}; sleep 0.1; echo "RESULT: $1"`),
  ]);
  writeSpeakers(place.folder, {
    quick: stays('say "RESULT: $t"; over'),
    // Every third one, more or less, breaks off its turn.
    odd: stays('case $t in *3|*6|*9) exit 7;; *2) error 1 no;; *) say "RESULT: $t"; over;; esac'),
    hangs: `${MARK}; open; say "RESULT: half"; mine=$id; hear; id=$mine; over cancelled; hear`,
    deaf: { script: `trap '' TERM; ${MARK}; open; ${GOES_ON}`, timeout: 1 },
  });
  // One of them ends with each turn, and of one there may be only two.
  writePlugin(place.folder, "quick", { script: stays('say "RESULT: $t"; over'), concurrent: 2 });
  writePlugin(place.folder, "once", { script: stays('case $t in *3|*6|*9) exit 7;; *2) error 1 no;; *) say "RESULT: $t"; over;; esac'), multi_turn: false });
  enable(place.folder, "quick", "once");
  const roll = dice(7);
  let isFull = false;
  const disk = async (path: string, text: string): Promise<void> => {
    if (isFull) throw full();
    await replaceFile(path, text);
  };
  const core = await Core.prepare({ folder: place.folder, home: "/nonexistent", keepDays: 0, say: place.say, disk, environment: process.env });
  await core.begin();
  t.after(() => core.stopAgents().then(() => core.end()));
  const texts = new Map<string, string[]>();
  const statuses = new Set<number>();
  /** Null if the disk was full. Nothing else may go wrong. */
  const tried = async (work: Promise<Answer>): Promise<Answer | null> => {
    try {
      const answer = await work;
      statuses.add(answer.status);
      return answer;
    } catch (error) {
      assert.equal(errorCode(error), "ENOSPC");
      return null;
    }
  };
  let number = 0;
  const newTask = () => {
    const target = ["cli:quick", "cli:quick", "cli:hangs", "cli:deaf", "cli:once", "acp:quick", "quick:one", "acp:odd", "acp:hangs", "acp:deaf", "once:one"][roll(11)] ?? "";
    return { target, text: `t${(number += 1)}`, report: false, run: null, folder: null, model: null, effort: null };
  };
  /** By their labels, the texts of the tasks. */
  const batches = new Map<string, readonly string[]>();
  let asked = 0;
  /** Null for a session that did not begin. Each task has a second for its wait in line, and one for its turn. */
  const rowsOf = async (run: string): Promise<readonly { readonly sid: string | null; readonly status: string; readonly result: string }[]> => {
    const { status, body } = await core.wait(me, { run, timeout: 60, summary: null });
    assert.deepEqual([status, body["timed_out"]], [200, false]);
    return body["sessions"] as unknown as Awaited<ReturnType<typeof rowsOf>>;
  };
  const step = async (): Promise<void> => {
    const [sid, said] = [...texts].at(-1 - roll(4)) ?? ["", []];
    const what = roll(11);
    if (what < 3 || sid === "") {
      const task = newTask();
      const answer = await tried(core.start(me, task));
      if (answer?.status === 200) texts.set(String(answer.body["sid"]), [task.text]);
    } else if (what === 10 && asked < 60) {
      asked += 1; // Of more than 64, the first ones would be forgotten.
      const run = `r-${(number += 1)}`;
      const tasks = Array.from({ length: 1 + roll(6) }, (_, n) => ({ id: `${n}`, task: newTask(), limit: 1 }));
      const answer = await tried(core.startBatch(me, { run, tasks, most: 1 + roll(6), timeout: roll(2) === 0 ? null : 1 }));
      if (answer?.status === 200) batches.set(run, tasks.map(({ task }) => task.text));
    } else if (what < 6) {
      const text = `t${(number += 1)}`;
      said.push(text);
      await tried(core.send(me, { sid, text }));
    } else if (what < 8) await tried(core.stop(me, sid));
    else if (what < 9) await tried(core.wait(me, { sid, timeout: 1 }));
    else if (roll(3) === 0) await tried(core.archive(me, sid));
  };
  let steps = 0; // A quick computer does not have to do more of them than others.
  const end = performance.now() + 5000;
  const toggle = setInterval(() => (isFull = roll(3) === 0), 40);
  await Promise.all(Array.from({ length: 8 }, async () => {
    while (performance.now() < end && (steps += 1) <= 200) await step();
  }));
  clearInterval(toggle);
  isFull = false;
  for (const [run, words] of batches) {
    for (const [n, { sid, status, result }] of (await rowsOf(run)).entries()) {
      const text = words[n] ?? "";
      const isLate = /^FAIL (concurrency limit timeout: (cli|acp|quick) concurrency limit|task timeout after 1s)$/.test(result);
      assert.ok(status === (result === text || result === "half" ? "ok" : isLate ? "timed_out" : "failed"), `${status} ${result}`);
      if (sid !== null) texts.set(sid, [...(texts.get(sid) ?? []), text]);
    }
  }
  for (const sid of texts.keys()) await core.stop(me, sid);
  // No place is lost, whatever has gone wrong.
  const last = await Promise.all(Array.from({ length: 8 }, (_, n) => core.start(me, { ...newTask(), target: n < 4 ? "cli:quick" : n < 6 ? "acp:quick" : "quick:one" })));
  assert.deepEqual(last.map(({ status }) => status), Array(8).fill(200));
  for (const { body } of last) texts.set(String(body["sid"]), Array.from({ length: 8 }, (_, n) => `t${number - n}`));
  await core.stopAgents();
  await core.end();
  assert.deepEqual(leftIn(place.folder), []);
  const sessions = sessionsIn(place.folder);
  assert.deepEqual(Object.keys(sessions).toSorted(), [...texts.keys()].toSorted()); // None that nobody was told of.
  for (const [sid, said] of texts) {
    const { activity, result } = sessions[sid] ?? { activity: "", result: "" };
    assert.ok(activity === "done" || activity === "failed", `${sid}: ${activity}`);
    assert.ok([...said, ...ENDS].includes(result), `${sid}: ${result}`);
  }
  assert.ok(texts.size > 3 && statuses.has(200) && statuses.size > 1, `${texts.size} ${[...statuses].join()}`);
  assert.ok(batches.size > 1, `${batches.size}`);
  assert.deepEqual(place.said.filter((line) => !line.startsWith("cannot save registry.json: [Errno 28]")), []);
});

/** A turn that does not end as long as the test holds it, and that is over soon if nobody does. */
const held = (kind: string): string => `touch ../held-${kind}; n=0; while [ -e ../hold ] && [ $n -lt 600 ]; do sleep 0.1; n=$((n+1)); done`;
/** Milliseconds after the request, or a moment that a slow computer reaches later than others. */
type Moment = number | "while it runs" | "after its end";
/** A command and an agent that stays. Both are asked at the same time: that takes only half as many servers. */
const KINDS = ["cli", "acp"] as const;
type Scripts = Readonly<Record<(typeof KINDS)[number], string>>;

/** Starts a server for each moment, some side by side, lets a task of each kind run into it, and calls `work` then. */
async function atEachMoment(
  t: TestContext,
  scripts: Scripts,
  work: (server: Server, place: string, moment: Moment, answers: Promise<readonly (Raw | null)[]>) => Promise<void>,
): Promise<void> {
  const moments: Moment[] = [...Array.from({ length: 12 }, (_, n) => n * 24), "while it runs", "after its end"];
  await Promise.all(Array.from({ length: 4 }, async () => {
    for (let moment = moments.shift(); moment !== undefined; moment = moments.shift()) {
      const place = folder(t);
      writeTargets(place, [talker("talks", scripts.cli)]);
      writeSpeakers(place, { talks: scripts.acp });
      if (moment === "while it runs") writeFileSync(join(place, "hold"), "");
      const server = await served(t, { folder: place });
      const answers = Promise.all(KINDS.map((kind) => begin(server, `${kind}:talks`)));
      const areOver = (): boolean => {
        const results = Object.values(sessionsIn(place)).map(({ result }) => result);
        return results.length === KINDS.length && results.every((result) => result === "one");
      };
      if (moment === "while it runs") await until("they run", () => KINDS.every((kind) => existsSync(join(place, `held-${kind}`))));
      else if (moment === "after its end") await until("they are over", areOver);
      else await new Promise((resolve) => setTimeout(resolve, Number(moment)));
      await work(server, place, moment, answers);
    }
  }));
}

/** The answer to a /start, or null if the server has ended before it. */
const begin = (server: Server, target: string): Promise<Raw | null> => {
  return server.ask("POST", "/start", JSON.stringify({ target, text: "one" })).then((raw) => (raw.status === 0 ? null : raw), () => null);
};
/** The sids that somebody has been told of. */
const sidsIn = (answers: readonly (Raw | null)[]): string[] => {
  return answers.flatMap((answer) => (answer?.status === 200 ? [(JSON.parse(answer.body) as { sid: string }).sid] : [])).toSorted();
};

test("a SIGTERM at any moment of a turn: nothing is left, and the session says what has happened", async (t) => {
  const cli = `${MARK}; sleep 0.1; ${held("cli")}; echo "RESULT: $3"`;
  const acp = stays(`sleep 0.1; ${held("acp")}; say "RESULT: $t"; over`);
  await atEachMoment(t, { cli, acp }, async (server, place, moment, started) => {
    server.kill("SIGTERM");
    assert.equal(await server.over, 0, server.said());
    assert.deepEqual(leftIn(place), []);
    const [answers, sessions] = [await started, Object.entries(sessionsIn(place))];
    // Whoever has a sid finds the session, and nobody has one without a sid.
    const told = answers.map((answer) => answer?.body).join();
    assert.deepEqual(sessions.map(([found]) => found).toSorted(), sidsIn(answers), `${moment}: ${told} ${server.said()}`);
    const states = sessions.map(([, { activity, result }]) => `${activity} ${result}`);
    if (moment === "while it runs") assert.deepEqual(states, KINDS.map(() => "failed FAIL paihuo stopped"));
    else if (moment === "after its end") assert.deepEqual(states, KINDS.map(() => "done one"));
    else assert.ok(states.every((state) => ["done one", "failed FAIL paihuo stopped"].includes(state)), `${moment}: ${states}`);
    assert.doesNotMatch(server.said(), /Error/);
  });
});

test("a SIGKILL at any moment of a turn: afterwards the session is right, and the conversation goes on", async (t) => {
  const cli = `${MARK}; if [ "$1" = --new ]; then sleep 0.3; ${held("cli")}; fi; echo "RESULT: $3"`;
  const acp = stays(`if [ "$t" = one ]; then sleep 0.3; ${held("acp")}; fi; say "RESULT: $t"; over`);
  await atEachMoment(t, { cli, acp }, async (first, place, moment, started) => {
    first.kill("SIGKILL");
    await first.over;
    const told = sidsIn(await started);
    const second = await served(t, { folder: place });
    const sessions = Object.entries(sessionsIn(place));
    const known = sessions.map(([sid]) => sid);
    for (const kind of KINDS) {
      const [mine, all] = [told, known].map((sids) => sids.filter((sid) => sid.startsWith(`${kind}-`)));
      if (mine?.length !== 0) assert.deepEqual(all, mine, `${moment}`);
    }
    const send = async (sid: string): Promise<number> => (await second.ask("POST", "/send", JSON.stringify({ sid, text: "two" }))).status;
    for (const [sid, { activity, result }] of sessions) {
      // On a slow computer the turn may be over although it should not be yet.
      const right = [...(moment === "while it runs" ? [] : ["done one"]), ...(moment === "after its end" ? [] : ["failed FAIL paihuo restarted"])];
      assert.ok(right.includes(`${activity} ${result}`), `${moment}: ${activity} ${result}`);
      if (moment === "while it runs") assert.equal(await send(sid), 409);
    }
    if (moment === "while it runs") unlinkSync(join(place, "hold"));
    await Promise.all(known.map(async (sid) => {
      await until("the old agent has ended", async () => (await send(sid)) === 200);
      await until("the next turn is over", () => sessionsIn(place)[sid]?.activity !== "processing");
      assert.equal(sessionsIn(place)[sid]?.result, "two");
    }));
    second.kill("SIGTERM");
    assert.equal(await second.over, 0);
    assert.deepEqual(leftIn(place), []);
  });
});
