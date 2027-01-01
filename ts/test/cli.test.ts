import assert from "node:assert/strict";
import * as fs from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";

import { archive } from "../src/core/archive.ts";
import { Cli, OPENED } from "../src/core/cli.ts";
import { Logs } from "../src/core/logs.ts";
import { spentSeconds, systemClock } from "../src/os/clock.ts";
import { replaceFile } from "../src/os/files.ts";
import { Float } from "../src/os/json.ts";
import type { JsonValue } from "../src/os/json.ts";
import { lockLog } from "../src/os/lock.ts";
import { runInTerminal } from "../src/os/terminal.ts";
import { cliVectors, nobody, plain, runner, shell, talker, writeTargets } from "./cli-help.ts";
import type { Runner } from "./cli-help.ts";
import { folder, until } from "./help.ts";
import { HandDisk, full, turn } from "./store-help.ts";

const { SESSION_STAYS: STAYS, RUNS_ON } = cliVectors.words;
const FINE = { exit_code: 0, stdout: "", stderr: "" };
/**
 * For a minute. It has an end of its own, because a test run may be killed. The steps are long: between
 * two of them a shell misses a SIGINT, and with steps of 0.1 s that was one of forty.
 */
const GOES_ON = "n=0; while [ $n -lt 35 ]; do sleep 1.7; n=$((n+1)); done";
/** Says one line, and goes on until it is ended. */
const HANGS = `echo up; ${GOES_ON}`;
/** Remembers what it was told, in a file next to the logs. */
const TALKS = 'echo "$2: $3" >> ../talk; echo "$1 $(grep -c . ../talk)"';
/** Its child goes on for some seconds and holds the output open. It says its number first. */
const LEAVES = "(n=0; while [ $n -lt 100 ]; do sleep 0.1; n=$((n+1)); done) & echo $!; echo over";

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

function seconds(value: JsonValue | undefined): number {
  assert.ok(value instanceof Float, String(value));
  return value.value;
}

/** Waits until a session has said so many lines, and returns them. */
async function said({ log }: Runner, sid: string, count = 1): Promise<string[]> {
  let lines: string[] = [];
  await until(`${count} lines of ${sid}`, () => {
    lines = fs.existsSync(log(`${sid}.md`)) ? fs.readFileSync(log(`${sid}.md`), "utf8").split("\n").slice(0, -1) : [];
    return lines.length >= count;
  });
  return lines;
}

/** What a refusal has to leave as it was: the entry and the log. */
function kept({ store, log }: Runner, sid: string): string {
  return JSON.stringify([[...(store.get(sid) ?? [])], fs.readFileSync(log(`${sid}.md`), "utf8")]);
}

describe("a task", () => {
  test("is on the disk before its command begins, and so is its end before anybody is told", async (t) => {
    // The command looks into registry.json itself.
    const place = await runner(t, [shell("looks", 'grep -E "activity|preview" ../registry.json; echo "RESULT: $1"')]);
    const { status, body } = await place.cli.start({ name: "looks", text: "派活 $HOME", run: "r", folder: null });
    const sid = String(body["sid"]);
    assert.match(sid, /^cli-[0-9a-f]{8}-[0-9a-f-]{27}$/);
    assert.deepEqual([status, body], [200, { ...FINE, stdout: `{"sid": "${sid}"}`, sid, run: "r" }]);
    const entry = await place.over(sid);
    assert.match(fs.readFileSync(place.log(`${sid}.md`), "utf8"), /"activity": "processing",\n *"preview": "派活 \$HOME",\nRESULT: 派活 \$HOME\n$/);
    assert.deepEqual(entry, {
      ...{ target: "cli:looks", run: "r", at: entry["at"], kind: "cli", folder: join(place.folder, "workspace") },
      ...{ activity: "done", result: "派活 $HOME", preview: entry["preview"], expired: true, extract: "last-line" },
      ...{ duration_sec: entry["duration_sec"], process_exit_code: 0, settled: true },
    });
    await until("its end is on the disk", () => place.readRegistry().includes('"activity": "done"'));
    assert.deepEqual(place.store.run("r"), [sid]);
    assert.equal(fs.statSync(place.log(`${sid}.stderr.log`)).mode & 0o777, 0o600);
  });

  test("a refusal starts nothing", async (t) => {
    const place = await runner(t, [shell("echo", "echo x")]);
    const ask = (name: string, folder: string | null) => place.cli.start({ name, text: "x", run: null, folder });
    assert.deepEqual(await ask("none", null), { status: 400, body: { error: "unknown cli target" } });
    assert.equal((await ask("echo", "relative")).status, 400);
    assert.equal((await ask("echo", place.folder)).status, 403);
    assert.deepEqual(place.store.sids(), []);
  });

  test("the folder and the variables are those that it may have", async (t) => {
    const environment = { PATH: process.env["PATH"], KEPT: "yes", NODE_KEY: "secret-1", FAR_KEY: "secret-2", GONE_KEY: "secret-3" };
    const place = await runner(t, [shell("env", "pwd; env | sort")], { environment, roots: ["/"] });
    const config = (name: string, rows: unknown): void => fs.writeFileSync(join(place.folder, name), JSON.stringify(rows));
    config("nodes.json", [{ name: "box", token_env: "GONE_KEY" }]);
    await place.parts.targets.tokenNames(); // As at the start of paihuo.
    config("nodes.json", [{ token_env: "NODE_KEY", bad: true }, 5]);
    config("a2a-targets.json", [{ token_env: ["x"] }, { token_env: "FAR_KEY" }]);
    const project = folder(t);
    const sid = await place.start("env", "x", { folder: project });
    await place.over(sid);
    const [where, ...variables] = fs.readFileSync(place.log(`${sid}.md`), "utf8").trimEnd().split("\n");
    assert.equal(where, project);
    assert.ok(variables.includes("KEPT=yes"));
    assert.doesNotMatch(variables.join("\n"), /secret/);
  });

  test("a command that cannot start says why in the log of its errors", async (t) => {
    const place = await runner(t, [{ name: "none", cmd: "/nonexistent/cli", extract: "last-line" }, talker("mute", "x", { cmd: "/nonexistent/x" })]);
    const sid = await place.start("none");
    const reason = "[Errno 2] No such file or directory: '/nonexistent/cli'";
    const { activity, result, preview, duration_sec: spent, process_exit_code: exit } = await place.over(sid);
    assert.deepEqual([activity, result, preview, spent, exit], ["failed", `FAIL cannot start: ${reason}`, reason, null, null]);
    assert.deepEqual([fs.readFileSync(place.log(`${sid}.stderr.log`), "utf8"), await said(place, sid, 0)], [reason, []]);
    // A zero byte is in no argument, and a conversation that no agent has heard of is none.
    const other = await place.start("mute", "a\0b");
    assert.deepEqual([(await place.over(other))["result"], place.field(other, "session")], ["FAIL cannot start: embedded null byte", ""]);
  });

  test("a log that cannot be written fails the turn, and nothing runs", async (t) => {
    const place = await runner(t, [shell("echo", "touch ../ran; echo x")]);
    fs.rmdirSync(place.log(""));
    fs.writeFileSync(join(place.folder, "logs"), "");
    const { activity, result } = await place.over(await place.start("echo"));
    assert.deepEqual([activity, String(result).slice(0, 17)], ["failed", "FAIL log error: ["]);
    assert.ok(!fs.existsSync(join(place.folder, "ran")));
    fs.rmSync(join(place.folder, "logs"));
    assert.equal((await place.over(await place.start("echo")))["result"], "x"); // It is made again.
  });
});

describe("the end of a turn", () => {
  test("comes after the children had a moment for their last words", async (t) => {
    const place = await runner(t, [shell("late", "(sleep 0.3; echo RESULT: from the child) & echo over")]);
    const sid = await place.start("late");
    const looks: number[] = [];
    const watch = setInterval(() => looks.push(place.store.spent(sid) ?? NaN), 5);
    const entry = await place.over(sid);
    clearInterval(watch);
    assert.deepEqual([entry["result"], entry["process_exit_code"]], ["from the child", 0]);
    // With the end of the command its time stands still. How long that is depends on the computer.
    const [before, last = NaN] = looks.filter((spent) => !Number.isNaN(spent)).slice(-2);
    assert.deepEqual([before, spentSeconds(last)], [last, seconds(entry["duration_sec"])]);
  });

  test("does not wait for what a command has left behind, and leaves it alone", async (t) => {
    const place = await runner(t, [talker("leaves", LEAVES)]);
    const sid = await place.start("leaves");
    const [child = ""] = await said(place, sid);
    t.after(() => alive(Number(child)) && process.kill(Number(child), "SIGKILL"));
    assert.equal((await place.over(sid))["result"], "over");
    assert.ok(alive(Number(child)));
    // It has the log open, but not its lock: the next turn begins, with a log of its own.
    const before = fs.statSync(place.log(`${sid}.md`)).ino;
    assert.equal((await place.cli.send(sid, "next")).status, 200);
    await said(place, sid);
    assert.notEqual(fs.statSync(place.log(`${sid}.md`)).ino, before);
  });

  test("after its time is up, all of its group are gone", async (t) => {
    const stubborn = `trap '' INT TERM; sh -c 'trap "" INT TERM; echo $$; ${GOES_ON}' & wait; ${GOES_ON}`;
    const place = await runner(t, [shell("slow", HANGS, { timeout: 1 }), shell("stubborn", stubborn, { timeout: 1 })]);
    const [slow, deaf] = [await place.start("slow"), await place.start("stubborn")];
    const [child = ""] = await said(place, deaf);
    const [first, second] = [await place.over(slow), await place.over(deaf)];
    assert.deepEqual([first["activity"], first["result"], first["process_exit_code"]], ["failed", "FAIL timeout after 1s", -15]);
    assert.deepEqual([second["result"], second["process_exit_code"]], ["FAIL timeout after 1s", -9]);
    assert.ok(seconds(first["duration_sec"]) >= 1 && seconds(first["duration_sec"]) < 5);
    assert.ok(!alive(Number(child)));
    assert.deepEqual(await said(place, slow), ["up"]);
  });

  test("a full disk loses nothing: the turn is over, and is written as soon as that is possible", async (t) => {
    let isFull = false;
    const disk = (path: string, text: string): Promise<void> => (isFull ? Promise.reject(full()) : replaceFile(path, text));
    const place = await runner(t, [talker("waits", 'while [ ! -e ../go ]; do sleep 0.05; done; echo "RESULT: $3"')], { disk });
    const sid = await place.start("waits", "one");
    isFull = true;
    fs.writeFileSync(join(place.folder, "go"), "");
    assert.equal((await place.over(sid))["result"], "one");
    assert.match(place.readRegistry(), /"activity": "processing"/);
    // The next turn cannot begin, and nothing of the last one is lost.
    const before = kept(place, sid);
    await assert.rejects(place.cli.send(sid, "two"), { code: "ENOSPC" });
    await assert.rejects(place.cli.start({ name: "waits", text: "x", run: "r", folder: null }), { code: "ENOSPC" });
    assert.deepEqual([kept(place, sid), place.store.sids(), place.store.run("r")], [before, [sid], []]);
    isFull = false;
    assert.equal((await place.cli.send(sid, "two")).status, 200);
    assert.equal((await place.over(sid))["result"], "two");
    await until("it is written", () => place.readRegistry().includes('"result": "two"'));
  });
});

test("a mistake of ours ends the turn, and stderr says where it is", async (t) => {
  const turns = [{ state: "completed", result: "one", changed: "2026-12-24T01:02:03.000Z", size: 4, extract: "last-line" }];
  const over = { kind: "cli", target: "cli:talks", activity: "done", expired: true, settled: true, session: "s" };
  const sessions = { "cli-1": { ...over, inbound: { context: "c", turns } }, "cli-2": over };
  const place = await runner(t, [talker("talks", "echo x")], { registry: { sessions } });
  const slip = (): never => {
    throw new TypeError("a slip");
  };
  class SlippingLogs extends Logs {
    override size = slip; // It is asked for at the end of the turn of an A2A client.
  }
  const { agents } = place.parts;
  const slipping = { start: slip, endAll: () => agents.endAll() } as unknown as typeof agents;
  const cases = [
    { sid: "cli-1", parts: { ...place.parts, logs: new SlippingLogs(place.folder) }, result: "FAIL internal error" },
    { sid: "cli-2", parts: { ...place.parts, agents: slipping }, result: "FAIL log error: a slip" },
  ];
  for (const { sid, parts, result } of cases) {
    assert.equal((await new Cli(parts).send(sid, "next")).status, 200);
    const { activity, result: found, expired, settled } = await place.over(sid);
    assert.deepEqual([activity, found, expired, settled], ["failed", result, true, true]);
    const [line = "", ...others] = place.said.splice(0);
    assert.match(line, /^TypeError: a slip\n +at .*cli\.test\.ts/);
    assert.deepEqual(others, []);
  }
  // Else its client would wait for ever.
  const { turns: found } = plain(place.field("cli-1", "inbound") ?? null) as { turns: { state: string; result: string }[] };
  assert.deepEqual(found.map(({ state, result }) => [state, result]), [["completed", "one"], ["failed", "FAIL internal error"]]);
});

test("no turn leaves a file open", async (t) => {
  const place = await runner(t, [talker("talks", 'echo "$3"'), { name: "none", cmd: "/nonexistent/cli", extract: "last-line" }]);
  const open = (): number => fs.readdirSync("/dev/fd").length;
  const sid = await place.start("talks");
  await place.over(sid);
  const before = open();
  for (let n = 0; n < 5; n += 1) {
    await place.cli.send(sid, "again");
    await place.over(sid);
    await place.over(await place.start("none"));
  }
  await until("all are closed", () => open() <= before);
});

describe("a stop", () => {
  test("ends the command with all that it has started, and has taken effect when it returns", async (t) => {
    const place = await runner(t, [shell("child", `sh -c 'echo $$; ${HANGS}' & wait`), talker("talks", "echo up; exec sleep 60")]);
    for (const [name, exit, note] of [["child", -15, {}], ["talks", -2, { note: STAYS }]] as const) {
      const sid = await place.start(name);
      const [first = ""] = await said(place, sid);
      assert.deepEqual(await place.cli.stop(sid), { status: 200, body: { ...FINE, ...note } });
      assert.ok(!place.cli.runs(sid));
      if (name === "child") assert.ok(!alive(Number(first)));
      const { activity, result, process_exit_code: code, duration_sec: spent } = await place.over(sid);
      assert.deepEqual([activity, result, code], ["done", "FAIL stopped", exit]);
      seconds(spent);
      assert.match(place.readRegistry(), /"result": "FAIL stopped"/);
      // Another one finds nothing to do, and says the same.
      assert.deepEqual(await place.cli.stop(sid), { status: 200, body: { ...FINE, ...note } });
    }
  });

  test("for good ends the command also if the disk is full, but then it is not archived", async (t) => {
    let isFull = false;
    const disk = (path: string, text: string): Promise<void> => (isFull ? Promise.reject(full()) : replaceFile(path, text));
    const place = await runner(t, [shell("hangs", HANGS)], { disk });
    const sid = await place.start("hangs");
    await said(place, sid);
    const { store, queue } = place.parts;
    const parts = { store, queue, acp: nobody, a2a: nobody, cli: place.cli };
    isFull = true;
    await assert.rejects(archive(parts, sid), { code: "ENOSPC" });
    assert.deepEqual([place.cli.runs(sid), place.field(sid, "result"), place.field(sid, "archived")], [false, "FAIL stopped", undefined]);
    isFull = false;
    assert.deepEqual(await archive(parts, sid), { status: 200, body: FINE });
    assert.equal(place.field(sid, "archived"), true);
  });

  test("before the command has begun: it never runs", async (t) => {
    const disk = new HandDisk();
    const place = await runner(t, [talker("talks", "touch ../ran; echo x")], { disk: disk.write });
    const started = place.start("talks");
    await until("it is being written", () => disk.isBusy);
    const [sid = ""] = place.store.sids();
    const stopped = place.cli.stop(sid);
    await turn();
    await disk.end();
    assert.equal(await started, sid);
    await until("its end is being written", () => disk.isBusy);
    assert.deepEqual([place.field(sid, "result"), place.field(sid, "duration_sec"), place.field(sid, "session")], ["FAIL stopped", null, ""]);
    await disk.end();
    assert.deepEqual(await stopped, { status: 200, body: FINE }); // No agent knows of that conversation.
    assert.ok(!fs.existsSync(join(place.folder, "ran")));
  });

  test("of one that the disk then refuses finds no session", async (t) => {
    const disk = new HandDisk();
    const place = await runner(t, [talker("talks", "echo x")], { disk: disk.write });
    const started = place.start("talks");
    await until("it is being written", () => disk.isBusy);
    const [sid = ""] = place.store.sids(); // Somebody has seen it in the list.
    const { store, queue } = place.parts;
    const archived = archive({ store, queue, acp: nobody, a2a: nobody, cli: place.cli }, sid);
    await turn();
    const refused = assert.rejects(started, { code: "ENOSPC" });
    await disk.end(full());
    await refused;
    const saved = store.saved(); // The disk has room again.
    await disk.end();
    await saved;
    assert.deepEqual(await archived, { status: 404, body: { error: "sid not found" } });
    assert.deepEqual([store.sids(), place.cli.runs(sid)], [[], false]);
  });

  test("while the next message comes ends the turn of that, too", async (t) => {
    const disk = new HandDisk();
    const over = { kind: "cli", target: "cli:talks", activity: "done", expired: true, settled: true, session: "s" };
    const registry = { sessions: { "cli-1": over } };
    const place = await runner(t, [talker("talks", "touch ../ran; echo x")], { disk: disk.write, registry });
    const stopped = place.cli.stop("cli-1");
    await until("the stop is being written", () => disk.isBusy);
    const sent = place.cli.send("cli-1", "next");
    await until("the message has its place", () => place.cli.runs("cli-1"));
    for (const what of ["the stop", "the next turn", "its end"]) {
      await until(`${what} is being written`, () => disk.isBusy);
      await disk.end();
    }
    assert.deepEqual([(await sent).status, await stopped], [200, { status: 200, body: { ...FINE, note: STAYS } }]);
    assert.deepEqual([place.field("cli-1", "result"), fs.existsSync(join(place.folder, "ran"))], ["FAIL stopped", false]);
  });

  test("of a session that is over settles it, and a failed one stays failed", async (t) => {
    const sessions = {
      "cli-old": { kind: "cli", target: "cli:gone", activity: "waiting_for_input", result: "x" },
      "cli-bad": { kind: "cli", target: "cli:gone", activity: "failed", result: "FAIL x" },
    };
    const place = await runner(t, [], { registry: { sessions } });
    for (const sid of ["cli-old", "cli-bad"]) assert.deepEqual(await place.cli.stop(sid), { status: 200, body: FINE });
    const states = ["cli-old", "cli-bad"].map((sid) => [place.field(sid, "activity"), place.field(sid, "expired")]);
    assert.deepEqual(states, [["done", true], ["failed", true]]);
  });

  test("the end of paihuo ends all of them side by side, and nothing begins any more", async (t) => {
    const place = await runner(t, [talker("talks", `trap '' INT TERM; ${HANGS}`), shell("hangs", HANGS)]);
    const sids = await Promise.all(["talks", "talks", "hangs", "hangs"].map((name) => place.start(name)));
    for (const sid of sids) await said(place, sid);
    const began = systemClock.now();
    await place.parts.turns.endAll("paihuo stopped");
    assert.ok(systemClock.now() - began < 9000); // For one of the first two alone it takes five seconds.
    for (const sid of sids) {
      assert.deepEqual([place.field(sid, "activity"), place.field(sid, "result")], ["failed", "FAIL paihuo stopped"]);
      seconds(place.field(sid, "duration_sec"));
    }
    const stopping = { status: 503, body: { error: "paihuo is stopping" } };
    assert.deepEqual(await place.cli.start({ name: "hangs", text: "x", run: null, folder: null }), stopping);
    assert.deepEqual(await place.cli.send(sids[0] ?? "", "x"), stopping);
  });
});

test("four run at the same time, and a place is free as soon as a turn is over", async (t) => {
  const place = await runner(t, [talker("talks", 'while [ ! -e "../$3" ]; do sleep 0.05; done; echo "$3"')]);
  const ask = (text: string) => place.cli.start({ name: "talks", text, run: null, folder: null });
  const answers = await Promise.all(Array.from({ length: 50 }, (_, n) => ask(n < 40 ? "one" : "two")));
  const good = answers.filter(({ status }) => status === 200).map(({ body }) => String(body["sid"]));
  const refused = answers.filter(({ status }) => status !== 200);
  assert.equal(good.length, cliVectors.limits.CLI_MAX_CONCURRENT);
  assert.ok(refused.every(({ status, body }) => status === 429 && body["error"] === "cli concurrency limit"));
  assert.deepEqual(place.store.sids().toSorted(), good.toSorted());
  const free: number[] = [];
  place.store.on(({ sid, why }) => {
    // Whoever hears of the end and asks for the next turn has to get it.
    if (why === "end") void place.cli.send(sid, "one").then(({ status }) => free.push(status));
  });
  fs.writeFileSync(join(place.folder, "one"), "");
  await until("each has gone on", () => free.length >= 4);
  assert.deepEqual(free.slice(0, 4), [200, 200, 200, 200]);
  await place.parts.turns.endAll("enough");
});

test("a task that stands in line begins as soon as it may, and only if it still may", async (t) => {
  const echo = shell("echo", 'echo "RESULT: $1"');
  const targets = [echo, shell("waits", "n=0; while [ ! -e ../go ] && [ $n -lt 600 ]; do sleep 0.1; n=$((n+1)); done")];
  const place = await runner(t, targets, { most: 1 });
  const first = await place.start("waits");
  const ask = (name: string) => {
    const line = { ms: 60_000, joined: () => (asked.hasJoined = true) };
    const asked = { hasJoined: false, answer: place.cli.start({ name, text: "x", run: null, folder: null }, line) };
    return asked;
  };
  // What is wrong with it anyway shows at once, and it stands in nobody's way.
  const none = ask("none");
  assert.deepEqual([await none.answer, none.hasJoined], [{ status: 400, body: { error: "unknown cli target" } }, false]);
  const [one, two] = [ask("echo"), ask("echo")];
  await until("both stand in line", () => one.hasJoined && two.hasJoined);
  assert.equal(place.store.sids().length, 1); // Nobody has heard of them yet.
  fs.writeFileSync(join(place.folder, "go"), "");
  const { status, body } = await one.answer;
  assert.equal(status, 200);
  assert.equal((await place.over(String(body["sid"])))["result"], "x");
  assert.equal((await two.answer).status, 200);

  // Rights that are taken away while it waits stay away, and the place is free again.
  await until("the place is free", () => place.store.sids().every((sid) => !place.cli.runs(sid)));
  fs.unlinkSync(join(place.folder, "go"));
  const again = await place.start("waits");
  const late = ask("echo");
  await until("it stands in line", () => late.hasJoined);
  writeTargets(place.folder, [targets[1] ?? echo]);
  await place.cli.stop(again);
  assert.deepEqual(await late.answer, { status: 400, body: { error: "unknown cli target" } });
  writeTargets(place.folder, targets);
  assert.equal((await place.over(await place.start("echo")))["result"], "hello");
  assert.deepEqual([place.field(first, "activity"), place.field(again, "result")], ["failed", "FAIL stopped"]);
});

describe("the next message", () => {
  test("goes on with the conversation, with the rights of the first turn", async (t) => {
    const says = `if [ "$1" = --resume ]; then echo "$1 $2"; else echo '{"id": "t-1"}'; fi`; // It makes the id itself.
    const place = await runner(t, [talker("ours", TALKS), talker("theirs", says, { new: [], session_id: "json-field:id" })]);
    const sid = await place.start("ours", "one");
    await place.over(sid);
    const id = place.field(sid, "session");
    assert.match(String(id), /^[0-9a-f-]{36}$/);
    assert.deepEqual(await place.cli.send(sid, "two"), { status: 200, body: { ...FINE, sid } });
    // Nothing of the last turn: after a crash this would be all that is known of the new one.
    const { activity, result, settled, duration_sec: spent, process_exit_code: exit, preview } = Object.fromEntries(place.store.get(sid) ?? []);
    assert.deepEqual([activity, result, settled, spent, exit, preview], ["processing", "", false, null, null, "two"]);
    assert.equal((await place.over(sid))["result"], "--resume 2");
    assert.equal(fs.readFileSync(join(place.folder, "talk"), "utf8"), `${id}: one\n${id}: two\n`);
    const other = await place.start("theirs");
    await place.over(other);
    assert.equal(place.field(other, "session"), "");
    await place.cli.send(other, "two");
    assert.deepEqual([(await place.over(other))["result"], place.field(other, "session")], ["--resume t-1", "t-1"]);
  });

  test("a refusal leaves all of the last turn as it was", async (t) => {
    const target = talker("talks", 'echo "$3"; echo error >&2');
    const place = await runner(t, [target, shell("once", "echo x"), shell("hangs", HANGS)], { roots: ["/"] });
    const project = folder(t);
    const sid = await place.start("talks", "one", { folder: project });
    await place.over(sid);
    const before = kept(place, sid);
    const refused = async (status: number, error: string | RegExp): Promise<void> => {
      const answer = await place.cli.send(sid, "two");
      assert.deepEqual([answer.status, kept(place, sid), place.cli.runs(sid)], [status, before, false]);
      assert.match(String(answer.body["error"]), typeof error === "string" ? new RegExp(`^${error}$`) : error);
    };
    const lock = await lockLog(place.log(`${sid}.md`)); // Such as a command from before a restart.
    await refused(409, "cli turn in progress");
    assert.deepEqual(await place.cli.stop(sid), { status: 409, body: { error: RUNS_ON } });
    await lock?.release();
    const busy = await Promise.all(Array.from({ length: 4 }, () => place.start("hangs")));
    await refused(429, "cli concurrency limit");
    for (const one of busy) await place.cli.stop(one);
    writeTargets(place.folder, [{ ...target, resume: undefined }]);
    await refused(400, "cli session cannot send");
    writeTargets(place.folder, []);
    await refused(400, "cli session cannot send");
    writeTargets(place.folder, [target]);
    fs.renameSync(project, `${project}-2`);
    await refused(400, "folder must be an existing directory");
    fs.renameSync(`${project}-2`, project);
    await place.cli.send(sid, "two");
    assert.equal((await place.over(sid))["result"], "two");
  });

  test("to a session that is archived, or that the clean-up removes, or without an id", async (t) => {
    const over = { kind: "cli", target: "cli:talks", activity: "done", expired: true, settled: true };
    const sessions = {
      "cli-archived": { ...over, session: "s", archived: true },
      "cli-removed": { ...over, session: "s", removed: true },
      "cli-none": over,
      "cli-odd": { ...over, session: 5 },
    };
    const place = await runner(t, [talker("talks", "echo x")], { registry: { sessions } });
    const answers = await Promise.all(Object.keys(sessions).map((sid) => place.cli.send(sid, "x")));
    const expired = [410, "cli session expired"];
    assert.deepEqual(answers.map(({ status, body }) => [status, body["error"]]), [expired, [404, "sid not found"], expired, expired]);
    assert.ok(Object.keys(sessions).every((sid) => !place.cli.runs(sid)));
  });

  test("finds no room if the last log cannot be removed: then nothing runs", async (t) => {
    const place = await runner(t, [talker("talks", 'echo "$3" >> ../ran; echo "$3"')]);
    const sid = await place.start("talks", "one");
    await place.over(sid);
    const errors = place.log(`${sid}.stderr.log`);
    fs.rmSync(errors);
    fs.mkdirSync(errors);
    assert.equal((await place.cli.send(sid, "two")).status, 200);
    const { activity, result, duration_sec: spent } = await place.over(sid);
    assert.deepEqual([activity, spent], ["failed", null]);
    assert.match(String(result), /^FAIL log error: \[Errno \d+\] .*: '.*\.stderr\.log'$/);
    assert.equal(fs.readFileSync(join(place.folder, "ran"), "utf8"), "one\n");
    fs.rmdirSync(errors);
    await place.cli.send(sid, "three"); // The conversation is not lost.
    assert.equal((await place.over(sid))["result"], "three");
  });

  test("gets back the right to write to the logs, or leaves all as it was", async (t) => {
    const place = await runner(t, [talker("talks", 'echo "$3"')]);
    const sid = await place.start("talks", "one");
    await place.over(sid);
    fs.chmodSync(place.log(""), 0o500);
    assert.equal((await place.cli.send(sid, "two")).status, 200);
    assert.deepEqual([(await place.over(sid))["result"], fs.statSync(place.log("")).mode & 0o777], ["two", 0o700]);
    const before = JSON.stringify([...(place.store.get(sid) ?? [])]);
    fs.rmSync(place.log(""), { recursive: true });
    fs.writeFileSync(join(place.folder, "logs"), "");
    await assert.rejects(place.cli.send(sid, "three"), { code: /^(EEXIST|ENOTDIR)$/ });
    assert.deepEqual([JSON.stringify([...(place.store.get(sid) ?? [])]), place.cli.runs(sid)], [before, false]);
  });

  test("of several at once only one wins", async (t) => {
    const place = await runner(t, [talker("talks", 'echo "$3"; sleep 0.2')]);
    const sid = await place.start("talks");
    await place.over(sid);
    const texts = ["a", "b", "c", "d"];
    const statuses = (await Promise.all(texts.map((text) => place.cli.send(sid, text)))).map(({ status }) => status);
    assert.deepEqual(statuses.toSorted(), [200, 409, 409, 409]);
    assert.equal((await place.over(sid))["result"], texts[statuses.indexOf(200)]);
  });

  test("does not lose the conversation of an A2A client if paihuo is killed as it begins", async (t) => {
    const turns = [{ state: "completed", result: "one", changed: "2026-12-24T01:02:03.000Z", size: 30, extract: "last-line" }];
    const over = { kind: "cli", target: "cli:theirs", activity: "done", expired: true, settled: true, session: "" };
    /** What a kill would leave on the disk while the log of the last turn has another name already. */
    const left: string[] = [];
    const disk = async (path: string, text: string): Promise<void> => {
      if (fs.existsSync(join(path, "../logs/cli-1.1.md"))) left.push(fs.readFileSync(path, "utf8"));
      await replaceFile(path, text);
    };
    const theirs = talker("theirs", 'echo "$1 $2"', { new: [], session_id: "json-field:id" });
    const registry = { sessions: { "cli-1": { ...over, inbound: { context: "c", turns } } } };
    const place = await runner(t, [theirs], { disk, registry });
    fs.writeFileSync(place.log("cli-1.md"), '{"id": "t-1"}\n');
    await place.cli.send("cli-1", "two");
    assert.equal((await place.over("cli-1"))["result"], "--resume t-1");
    const [first = ""] = left; // Only its log had the id.
    const { sessions } = JSON.parse(first) as { sessions: Record<string, { session: string; activity: string }> };
    assert.deepEqual([sessions["cli-1"]?.activity, sessions["cli-1"]?.session], ["done", "t-1"]);
  });

  test("keeps the turns of an A2A client apart", async (t) => {
    const turns = [{ state: "completed", result: "one", changed: "2026-12-24T01:02:03.000Z", size: 4, extract: "last-line" }];
    const over = { kind: "cli", target: "cli:talks", activity: "done", expired: true, settled: true, session: "s" };
    let isFull = false;
    const disk = (path: string, text: string): Promise<void> => (isFull ? Promise.reject(full()) : replaceFile(path, text));
    const place = await runner(t, [talker("talks", 'echo "RESULT: FAIL $3"')], {
      disk,
      registry: { sessions: { "cli-1": { ...over, inbound: { context: "c", turns } } } },
    });
    fs.writeFileSync(place.log("cli-1.md"), "one\n");
    isFull = true;
    await assert.rejects(place.cli.send("cli-1", "two"), { code: "ENOSPC" });
    assert.deepEqual([await place.parts.logs.read("cli-1"), fs.existsSync(place.log("cli-1.1.md"))], ["one\n", false]);
    isFull = false;
    await place.cli.send("cli-1", "two");
    await place.over("cli-1");
    assert.equal(fs.readFileSync(place.log("cli-1.1.md"), "utf8"), "one\n");
    const inbound = place.field("cli-1", "inbound");
    assert.ok(inbound instanceof Map);
    const [first, second, ...others] = [...(inbound.get("turns") as readonly JsonValue[])];
    assert.deepEqual([Object.fromEntries(first as Map<string, JsonValue>), others], [turns[0], []]);
    const { state, result, size } = Object.fromEntries(second as Map<string, JsonValue>);
    assert.deepEqual([state, result, size], ["failed", "FAIL two", 17]);
  });
});

describe("opening a conversation", () => {
  test("marks the session opened, refuses later sends, suppresses stop note, and undoes on failure", async (t) => {
    const place = await runner(t, [
      talker("ok", 'echo "RESULT: $3"', { open: ["python3", "-c", "import sys; sys.exit(0)", "{id}"] }),
      talker("bad", 'echo "RESULT: $3"', { open: ["python3", "-c", "import sys; sys.exit('nope')", "{id}"] }),
      talker("silent-fail", 'echo "RESULT: $3"', { open: ["python3", "-c", "raise SystemExit(3)", "{id}"] }),
      talker("missing", 'echo "RESULT: $3"', { open: ["/nonexistent/open", "{id}"] }),
    ]);
    const okSid = await place.start("ok", "one");
    await place.over(okSid);
    assert.deepEqual(await place.cli.stop(okSid), { status: 200, body: { ...FINE, note: STAYS } });
    assert.deepEqual(await place.cli.open(okSid), { status: 200, body: FINE });
    assert.equal(place.field(okSid, "opened"), true);
    assert.deepEqual(await place.cli.send(okSid, "two"), { status: 410, body: { error: OPENED } });
    assert.deepEqual(await place.cli.stop(okSid), { status: 200, body: FINE });
    // Opening again is allowed.
    assert.deepEqual(await place.cli.open(okSid), { status: 200, body: FINE });

    const badSid = await place.start("bad", "one");
    await place.over(badSid);
    assert.deepEqual(await place.cli.open(badSid), { status: 200, body: { exit_code: 1, stdout: "", stderr: "nope\n" } });
    assert.equal(place.field(badSid, "opened"), undefined);
    assert.equal((await place.cli.send(badSid, "two")).status, 200);

    const silentSid = await place.start("silent-fail", "one");
    await place.over(silentSid);
    const silentMsg = "`open` ended with exit code 3 and said nothing";
    assert.deepEqual(await place.cli.open(silentSid), { status: 200, body: { exit_code: 3, stdout: "", stderr: silentMsg } });
    assert.equal(place.field(silentSid, "opened"), undefined);

    const missSid = await place.start("missing", "one");
    await place.over(missSid);
    const miss = await place.cli.open(missSid);
    assert.equal(miss.status, 200);
    assert.equal(miss.body["exit_code"], 127);
    assert.match(String(miss.body["stderr"]), /`open` in cli-targets\.json cannot start:.*No such file or directory: '\/nonexistent\/open'/);
    assert.equal(place.field(missSid, "opened"), undefined);
  });

  test("runInTerminal handles escape codes, timeouts, closing fds, and full output", async (t) => {
    const cwd = folder(t);
    const run = (code: string, timeoutSec = 10) =>
      runInTerminal(["python3", "-c", code], { cwd, env: { PATH: process.env["PATH"] }, timeoutSec, stopSec: 1 });
    const stripped = await run("print('\\x1b[?25l\\x1b[1;31mnot\\x1b[0m found\\x1b[K')");
    assert.deepEqual(stripped, { kind: "exit", code: 0, output: "not found\n" });
    const closed = await run("import os, time\nfor fd in range(3): os.close(fd)\ntime.sleep(0.2)\nos._exit(7)");
    assert.deepEqual(closed, { kind: "exit", code: 7, output: "" });
    const timed = await run("while True: print('x' * 99)", 0.4);
    assert.equal(timed.kind, "timeout");
  });
});
