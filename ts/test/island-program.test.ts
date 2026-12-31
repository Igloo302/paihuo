/** The command of Vibe Island as a process: what it gets, how long it may take, and what is left of it. */

import assert from "node:assert/strict";
import { chmodSync, existsSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import { IslandProgram } from "../src/core/island-program.ts";
import { Targets } from "../src/core/targets.ts";
import { HandClock, caughtUp, systemClock } from "../src/os/clock.ts";
import type { Clock } from "../src/os/clock.ts";
import { Agents } from "../src/os/process.ts";
import { runningPrograms } from "../src/os/programs.ts";
import { passing } from "./acp-help.ts";
import { installation } from "./core-help.ts";
import { until } from "./help.ts";
import { me, writeIsland } from "./island-help.ts";

/** It has an end of its own, because a test run may be killed. */
const GOES_ON = "n=0; while [ $n -lt 300 ]; do sleep 0.1; n=$((n+1)); done";
/** Starts something that says nothing and is to stay, such as the app. */
const LEAVES = `(${GOES_ON}) </dev/null >/dev/null 2>&1 & echo $! > "$here/child-$1"`;

interface Options {
  readonly environment?: Readonly<Record<string, string>>;
  readonly running?: () => Promise<string>;
  /** Of its time limits. */
  readonly clock?: Clock;
}

function program(t: TestContext, script: string, { environment = {}, running = async () => "", clock = systemClock }: Options = {}) {
  const { folder, say } = installation(t, null);
  const path = writeIsland(folder, script);
  const agents = new Agents();
  const targets = new Targets(folder, folder, say);
  const command = new IslandProgram({ home: folder, folder, targets, environment: { PATH: process.env["PATH"], ...environment }, agents, clock, running });
  t.after(() => agents.endAll());
  const beside = (name: string): string => join(path, "..", name);
  const has = (name: string): boolean => existsSync(beside(name)) && readFileSync(beside(name), "utf8") !== "";
  const pidIn = (name: string): number => Number(readFileSync(beside(name), "utf8"));
  return { folder, path, command, agents, beside, has, pidIn };
}

function isRunning(pid: number): boolean {
  assert.ok(pid > 1);
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

test("it gets its words as they are, runs in the folder of paihuo, and sees no token", async (t) => {
  const script = 'pwd; cat; for word; do printf "<%s>" "$word"; done; env | sort >&2';
  const { folder, command } = program(t, script, { environment: { KEPT: "yes", BOX_KEY: "secret", FAR_KEY: "secret" } });
  writeFileSync(join(folder, "nodes.json"), '[{"name": "box", "token_env": "BOX_KEY"}]');
  writeFileSync(join(folder, "a2a-targets.json"), '[{"name": "far", "token_env": "FAR_KEY"}]');
  const words = ["start", "--x", "a b\n'\"$HOME", "", "\u6d3e\u6d3b \u{1f600}"];
  const said = await command.ask(words);
  assert.deepEqual([said?.exit, said?.stdout, said?.isLate], [0, `${folder}\n${words.map((word) => `<${word}>`).join("")}`, false]);
  assert.match(said?.stderr ?? "", /^KEPT=yes$/m);
  assert.doesNotMatch(said?.stderr ?? "", /secret|BOX_KEY|FAR_KEY/);
});

test("how it ends is told as paihuo.py tells it", async (t) => {
  const { command, path } = program(t, 'printf "a\\r\\nb\\rc\\377"; printf "why\\r\\n" >&2; case "$1" in kill) kill -9 $$;; *) exit "$1";; esac');
  assert.deepEqual(await command.ask(["3"]), { exit: 3, stdout: "a\nb\nc\ufffd", stderr: "why\n", isLate: false });
  assert.equal((await command.ask(["kill"]))?.exit, -9);
  assert.equal((await command.ask(["0"]))?.exit, 0);
  const none = async (...words: string[]) => (await command.ask(words)) ?? assert.fail();
  assert.deepEqual(await none("a\0b"), { exit: 127, stdout: "", stderr: "embedded null byte", isLate: false });
  assert.deepEqual(await none("x".repeat(3_000_000)), { exit: 127, stdout: "", stderr: `[Errno 7] Argument list too long: '${path}'`, isLate: false });
  chmodSync(path, 0o600);
  assert.deepEqual([(await none("0")).stderr, await command.isThere()], [`[Errno 13] Permission denied: '${path}'`, true]);
  rmSync(path);
  assert.deepEqual([(await none("0")).stderr, await command.isThere()], [`[Errno 2] No such file or directory: '${path}'`, false]);
});

test("an answer without an end does not fill the memory, and a long complaint is cut off", async (t) => {
  const { command } = program(t, 'yes "one line of many" | head -c 40000000; yes "\u{1f600}" | head -c 100000 >&2');
  const said = await command.ask(["sessions"]);
  assert.deepEqual([said?.exit, said?.stdout.length], [0, 16_000_000]);
  assert.deepEqual([...(said?.stderr ?? "")].length, 6000);
});

test("one that takes too long is ended, but not what it has started", async (t) => {
  const clock = new HandClock();
  const { command, has, pidIn } = program(t, `(${GOES_ON}) & echo $! > "$here/child"; printf 'half\\r\\n'; printf 'no\\r\\303' >&2; echo $$ > "$here/pid"; ${GOES_ON}`, { clock });
  const asked = command.ask(["start"]);
  await until("it has said something", () => has("pid"));
  await caughtUp();
  await clock.advance(59_999);
  assert.ok(isRunning(pidIn("pid")));
  await clock.advance(1);
  // It may stop anywhere, so nobody makes its lines like those of others.
  assert.deepEqual(await asked, { exit: 124, stdout: "half\r\n", stderr: "no\r\ufffd", isLate: true });
  await until("its end", () => !isRunning(pidIn("pid")));
  assert.ok(isRunning(pidIn("child"))); // It may be the app, or an agent that has begun to work.
  process.kill(pidIn("child"), "SIGKILL");
});

test("of a question that anybody may ask nothing is left", async (t) => {
  const clock = new HandClock();
  const { command, has, pidIn } = program(t, `(${GOES_ON}) & echo $! > "$here/child"; echo $$ > "$here/pid"; ${GOES_ON}`, { clock });
  const asked = command.ask(["start", "--list"], { seconds: 5, leavesNothing: true });
  await until("both run", () => has("pid"));
  await clock.advance(5000);
  assert.deepEqual(await asked, { exit: 124, stdout: "", stderr: "island timed out after 5s", isLate: true });
  await until("the end of all", () => !isRunning(pidIn("pid")) && !isRunning(pidIn("child")));
});

test("what it leaves behind does not hold up its answer", async (t) => {
  const { command, pidIn } = program(t, `(${GOES_ON}) & echo $! > "$here/child"; echo fine`);
  assert.deepEqual(await command.ask(["start"], { seconds: 20 }), { exit: 0, stdout: "fine\n", stderr: "", isLate: false });
  assert.ok(isRunning(pidIn("child")));
  process.kill(pidIn("child"), "SIGKILL");
});

test("at the end of paihuo it may finish what it does, but not go on for long", async (t) => {
  const clock = new HandClock();
  const script = `${LEAVES}; echo $$ > "$here/$1"; case "$1" in quick|list) while [ ! -e "$here/go" ]; do sleep 0.02; done; echo done;; *) trap 'exit 5' TERM; ${GOES_ON};; esac`;
  const { command, agents, has, pidIn, beside } = program(t, script, { clock });
  const [quick, hangs] = ["quick", "hangs"].map((name) => command.ask([name]));
  const [list, silent] = ["list", "silent"].map((name) => command.ask([name], { leavesNothing: true }));
  await until("all run", () => ["quick", "hangs", "list", "silent"].every(has));
  const over = command.end().then(() => agents.endAll()); // As the Core does it.
  writeFileSync(beside("go"), "");
  assert.deepEqual([(await quick)?.stdout, (await list)?.stdout], ["done\n", "done\n"]);
  await clock.advance(2999);
  assert.ok(isRunning(pidIn("hangs")));
  await clock.advance(1);
  assert.deepEqual([await hangs, await silent], [null, null]);
  await over;
  const runs = (name: string): boolean => isRunning(pidIn(name));
  assert.deepEqual(["hangs", "silent", "child-silent"].filter(runs), []);
  // Whoever was told that a task was handed over must not lose the one who works on it.
  const stay = ["child-quick", "child-hangs", "child-list"];
  assert.deepEqual(stay.filter(runs), stay);
  for (const name of stay) process.kill(pidIn(name), "SIGKILL");
  assert.equal(await command.ask(["quick"]), null);
});

test("a task that is handed over while paihuo ends is still one of ours, and who waits for more is refused", async (t) => {
  const { folder, clock, say, readRegistry } = installation(t, null);
  const script = `echo x > "$here/$1"; case "$1" in usage) exec sleep 20;; *) while [ ! -e "$here/go" ]; do sleep 0.02; done; echo '{"sid": "isl-1"}';; esac`;
  const here = join(writeIsland(folder, script), "..");
  const core = await Core.prepare({ folder, home: folder, keepDays: 0, clock, say, environment: { PATH: process.env["PATH"] }, running: async () => "" });
  await core.begin();
  const [task, hangs] = [
    core.start(me, { target: "claude", text: "x", report: false, run: null, folder: null, model: null, effort: null }),
    core.island(me, { what: "usage" }),
  ];
  await until("both run", () => existsSync(join(here, "start")) && existsSync(join(here, "usage")));
  const over = core.stopAgents().then(() => core.end());
  writeFileSync(join(here, "go"), "");
  assert.equal((await passing(clock, task, 0.1)).body["sid"], "isl-1"); // Ten times slower, for a slow computer.
  assert.deepEqual(await passing(clock, hangs, 10), { status: 503, body: { error: "paihuo is stopping" } });
  await passing(clock, over, 10);
  assert.match(readRegistry(), /"isl-1": \{\s+"target": "claude"/);
});

test("whether its app is open is looked for only if there is a command", async (t) => {
  let [looks, programs] = [0, "/sbin/launchd\n"];
  const running = async (): Promise<string> => {
    looks += 1;
    return programs;
  };
  const { command, path } = program(t, "exit 1", { running });
  assert.deepEqual([await command.isAppClosed(), looks], [true, 1]);
  programs = "";
  assert.deepEqual([await command.isAppClosed(), looks], [false, 2]);
  rmSync(path);
  assert.deepEqual([await command.isAppClosed(), looks], [false, 2]);
});

test("the programs that run, as ps has them", async (t) => {
  const { folder } = installation(t, null);
  const ps = (script: string): string => {
    const path = join(folder, "ps");
    writeFileSync(path, `#!/bin/sh\n${script}\n`, { mode: 0o755 });
    return path;
  };
  const long = 20_000; // Milliseconds, for a slow computer.
  assert.equal(await runningPrograms(ps('echo "$@"'), "darwin", long), "-axo comm=\n");
  assert.equal(await runningPrograms(ps("printf '/a/\\377\\n'"), "darwin", long), "/a/\ufffd\n");
  assert.equal((await runningPrograms(ps("yes /Applications/a | head -c 2000000"), "darwin", long)).length, 2_000_000);
  assert.equal(await runningPrograms(ps("echo /half; exit 1"), "darwin", long), "");
  assert.equal(await runningPrograms(ps("trap '' TERM; echo /half; exec sleep 20"), "darwin", 500), "");
  assert.equal(await runningPrograms(join(folder, "none"), "darwin"), "");
  assert.equal(await runningPrograms(ps("echo /sbin/init"), "linux"), ""); // There it gives no paths, and there is no app.
});
