/** Sessions with plugins: what is different from those of acp: targets. Which plugins there are is in plugins.test.ts. */

import assert from "node:assert/strict";
import * as fs from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import type { Answer } from "../src/core/answer.ts";
import { HandClock } from "../src/os/clock.ts";
import { replaceFile } from "../src/os/files.ts";
import { acpRunner, passing } from "./acp-help.ts";
import type { AcpOptions } from "./acp-help.ts";
import { cliVectors } from "./cli-help.ts";
import { until } from "./help.ts";
import { enable, writePlugin } from "./plugin-help.ts";
import type { PluginGiven } from "./plugin-help.ts";
import { full } from "./store-help.ts";

const FINE = { exit_code: 0, stdout: "", stderr: "" };
const refused = (status: number, error: string): Answer => ({ status, body: { error } });
const CANNOT = refused(400, "acp session cannot send");
const RESUMES = '{"sessionCapabilities": {"resume": {}}}';
/**
 * Writes down what it hears. "$t" is the text of a prompt, and what it does with that is up to the
 * test. "can" is what it can do, as JSON.
 */
const plays = (does: string, can = "{}"): string => `here=$(cd "\${0%/*}/../.." && pwd); echo $$ >> "$here/pids"
  heard() { hear; printf '%s\\n' "$line" >> "$here/heard"; }
  opened() { files=\${line#*'"files": "'}; files=\${files%%'"'*}; n=0; case $line in *session/new*) result '{"sessionId": "c-1"}';; *) result '{}';; esac; }
  heard; result '{"protocolVersion": 1, "agentCapabilities": ${can}}'; heard; opened
  while heard; do case $line in *session/cancel*) id=$mine; over cancelled; continue;; esac
    mine=$id; n=$((n+1)); t=\${line#*'"text": "'}; t=\${t%%'"'*}; ${does}; done`;
/** For most tests. */
const SAYS = plays('case $t in hang) say "on it";; fail) error 5 "no luck";; die) echo "it broke" >&2; exit 5;; *) say "RESULT: $t $n"; over;; esac');
/** Makes the file "$1" and hands it back. */
const HANDS = 'hand() { : > "$files/$1"; link "file://$files/$1"; }; link() { update "\\"agent_message_chunk\\", \\"content\\": {\\"type\\": \\"resource_link\\", \\"uri\\": \\"$1\\"}"; }';

async function begun(t: TestContext, plugin: PluginGiven = {}, options: AcpOptions = {}) {
  const place = await acpRunner(t, {}, options);
  const { folder, acp, store } = place;
  const install = (fields: PluginGiven = {}, name = "echo"): string => writePlugin(folder, name, { script: SAYS, ...fields });
  install(plugin);
  enable(folder, "echo");
  const lines = (name: string): string[] => {
    const path = join(folder, name);
    return fs.existsSync(path) ? fs.readFileSync(path, "utf8").split("\n").filter(Boolean) : [];
  };
  const params = (method: string): Record<string, unknown> => JSON.parse(lines("heard").findLast((line) => line.includes(method)) ?? "{}").params;
  const moving = <T>(work: Promise<T>): Promise<T> => (options.clock instanceof HandClock ? passing(options.clock, work, options.speed) : work);
  /** Sends a message, and returns the conclusion. */
  const turn = async (sid: string, text: string): Promise<unknown> => {
    assert.deepEqual(await moving(acp.send(sid, text)), { status: 200, body: { ...FINE, sid } });
    return (await place.over(sid))["result"];
  };
  return { ...place, install, lines, params, turn, moving, files: (sid: string) => join(folder, "logs/files", sid), keys: (sid: string) => [...(store.get(sid) ?? new Map()).keys()] };
}

const alive = (pid: number): boolean => {
  try {
    return process.kill(pid, 0);
  } catch {
    return false;
  }
};

describe("a task for a plugin", () => {
  test("tells it its target and what it accepts, and the entry says all of it", async (t) => {
    const place = await begun(t, { accepts: ["effort", "model"], version: "1.2" });
    const { status, body } = await place.ask("echo:two", "hello", { model: "m", effort: "高", folder: "/nonexistent", run: "r" });
    const sid = String(body["sid"]);
    assert.deepEqual([status, body], [200, { ...FINE, stdout: `{"sid": "${sid}"}`, sid, run: "r", ignored: ["folder"] }]);
    const entry = await place.over(sid);
    assert.deepEqual([entry["target"], entry["plugin"], entry["result"]], ["echo:two", "echo 1.2", "hello 1"]);
    const start = ["target", "run", "at", "kind", "folder", "activity", "result", "preview", "expired", "permission", "model", "effort", "plugin"];
    assert.deepEqual(place.keys(sid), [...start, "duration_sec", "process_exit_code", "settled", "files"]);
    const cwd = join(place.folder, "workspace");
    // Also the order is that of paihuo.py.
    assert.equal(place.lines("heard")[1], `{"jsonrpc": "2.0", "id": 2, "method": "session/new", "params": {"cwd": "${cwd}", "mcpServers": [], "_meta": {"paihuo": {"target": "two", "permission": "work", "model": "m", "effort": "高"}}}}`);
    assert.equal(await place.turn(sid, "more"), "more 2");
    assert.deepEqual(await place.acp.stop(sid), { status: 200, body: FINE });
    assert.deepEqual(await place.acp.send(sid, "x"), refused(410, "acp session expired"));
  });

  test("runs in the folder of the task only if it accepts one", async (t) => {
    const place = await begun(t, { script: plays('say "RESULT: $PWD"; over') });
    const project = join(place.folder, "workspace/app");
    fs.mkdirSync(project, { recursive: true });
    const none = await place.ask("echo:one", "x", { folder: project });
    assert.deepEqual([none.body["ignored"], (await place.over(String(none.body["sid"])))["result"]], [["folder"], join(place.folder, "workspace")]);
    place.install({ script: plays('say "RESULT: $PWD"; over'), accepts: ["folder"] });
    for (const [folder, status] of [["app", 400], ["/", 403], [place.folder, 403]] as const) assert.equal((await place.ask("echo:one", "x", { folder })).status, status);
    // A folder in the workspace is allowed for it, as for all others.
    const { body } = await place.ask("echo:one", "x", { folder: project, model: "m", effort: "e" });
    assert.deepEqual([body["ignored"], (await place.over(String(body["sid"])))["result"]], [["model", "effort"], project]);
    assert.deepEqual(place.params("session/new")["_meta"], { paihuo: { target: "one", permission: "work" } });
  });

  test("starts nothing if the plugin cannot be used, or does not have the target", async (t) => {
    const place = await begun(t, { api: 2 });
    const problem = "api is 2, but this paihuo knows only 1";
    const cannot = { status: 400, body: { error: "plugin cannot be used", stderr: problem } };
    assert.deepEqual(await place.ask("echo:one", "x", { model: "m" }), cannot);
    place.install();
    for (const name of ["", "One", "one:x"]) {
      const asked = place.acp.start({ kind: "echo", name, text: "x", run: null, folder: "/", model: null, effort: null });
      assert.deepEqual(await asked, refused(400, "unknown echo target"));
    }
    assert.deepEqual([place.store.sids(), place.parts.places.all(), place.lines("pids")], [[], [], []]);
  });

  test("that has waited in line gets the plugin as it is then", async (t) => {
    const place = await begun(t, { concurrent: 1, accepts: ["model"] });
    const first = await place.start("echo:one", "hang");
    let hasJoined = (): void => undefined;
    const joined = new Promise<void>((resolve) => (hasJoined = resolve));
    const line = { ms: 20_000, joined: () => hasJoined() };
    const second = place.ask("echo:one", "x", { line, model: "m" });
    await joined;
    place.install({ version: "2", concurrent: 1 });
    await place.acp.stop(first);
    const { body } = await second;
    assert.deepEqual([body["ignored"], place.field(String(body["sid"]), "plugin")], [["model"], "echo 2"]);
    const third = place.ask("echo:one", "x", { line });
    fs.rmSync(join(place.folder, "plugins/echo"), { recursive: true });
    await place.over(String(body["sid"]));
    await place.acp.stop(String(body["sid"]));
    // The place that it had is free again.
    assert.deepEqual([(await third).body["error"], place.parts.places.all()], ["plugin cannot be used", []]);
  });

  test("a plugin that does not begin leaves no folder for its files, wherever the user keeps them", async (t) => {
    const place = await begun(t, { files: true, script: 'hello; hear; echo "$line" >&2; error 7 "not signed in"; nap' });
    const elsewhere = join(place.folder, "elsewhere");
    for (const isElsewhere of [false, true]) {
      if (isElsewhere) {
        fs.rmSync(join(place.folder, "logs/files"), { recursive: true });
        fs.mkdirSync(elsewhere);
        fs.symlinkSync(elsewhere, join(place.folder, "logs/files"));
      }
      const { status, body } = await place.ask("echo:one");
      assert.deepEqual([status, body["error"], body["stderr"]], [502, "acp start failed", "acp error 7: not signed in"]);
      const [log = ""] = fs.readdirSync(join(place.folder, "logs")).filter((name) => name.endsWith(".stderr.log"));
      assert.match(fs.readFileSync(place.log(log), "utf8"), /"files": "[^"]*\/logs\/files\/acp-/); // It had one.
      assert.deepEqual(fs.readdirSync(join(place.folder, "logs/files")), []);
      fs.rmSync(place.log(log));
    }
    fs.unlinkSync(join(place.folder, "logs/files"));
    fs.writeFileSync(join(place.folder, "logs/files"), "a file");
    const { status, body } = await place.ask("echo:one");
    assert.deepEqual([status, /^\[Errno \d+\] /.test(String(body["stderr"]))], [502, true], String(body["stderr"]));
    assert.deepEqual([place.store.sids(), place.parts.places.all()], [[], []]);
  });

  test("a plugin gets only what it has asked for, and an agent of acp: nearly all", async (t) => {
    const environment = { PATH: process.env["PATH"], HOME: "/h", LC_X: "x", ECHO_TOKEN: "t", OTHER: "o", PAIHUO_PORT: "1", BOX_KEY: "k" };
    const script = plays('say "RESULT: $(env | sed "s/=.*//" | grep -E "^(HOME|LC_X|ECHO_TOKEN|OTHER|PAIHUO_PORT|BOX_KEY)$" | sort | tr "\\n" " ")"; over');
    const place = await begun(t, { script, env: ["ECHO_TOKEN", "PAIHUO_PORT", "BOX_KEY", "NOT_SET"] }, { environment });
    fs.writeFileSync(join(place.folder, "nodes.json"), '[{"name": "box", "token_env": "BOX_KEY"}]');
    const run = join(place.folder, "plugins/echo/run.sh");
    fs.writeFileSync(join(place.folder, "acp-targets.json"), JSON.stringify([{ name: "all", cmd: "/bin/sh", args: [run], permission: "work" }]));
    assert.equal((await place.over(await place.start("echo:one")))["result"], "ECHO_TOKEN HOME LC_X");
    const other = await place.start("all", "x", { model: "m" });
    assert.equal((await place.over(other))["result"], "ECHO_TOKEN HOME LC_X OTHER PAIHUO_PORT");
    assert.deepEqual([place.field(other, "plugin"), place.params("session/new")["_meta"]], [undefined, undefined]);
  });
});

describe("a plugin with a single turn", () => {
  test("has ended before anybody is told, and takes no message", async (t) => {
    const place = await begun(t, { multi_turn: false, concurrent: 1, script: SAYS.replace('"agentCapabilities": {}', `"agentCapabilities": ${RESUMES}`) });
    for (let n = 0; n < 3; n += 1) { // Each gives its place to the next one.
      const sid = await place.start("echo:one", "x");
      assert.equal(place.field(sid, "multi_turn"), false);
      assert.deepEqual(await place.acp.send(sid, "more"), CANNOT);
      const entry = await place.over(sid);
      assert.deepEqual([entry["activity"], entry["result"], entry["expired"], entry["process_exit_code"], "session" in entry], ["done", "x 1", true, null, false]);
      assert.deepEqual([place.lines("pids").map(Number).filter(alive), place.acp.runs(sid)], [[], false]);
      assert.deepEqual([await place.acp.send(sid, "more"), await place.acp.stop(sid), await place.acp.send(sid, "more")], [CANNOT, { status: 200, body: FINE }, CANNOT]);
      assert.equal(place.field(sid, "result"), "x 1");
    }
    assert.deepEqual(place.keys(place.store.sids()[0] ?? "").slice(9, 13), ["permission", "plugin", "multi_turn", "duration_sec"]);
  });

  test("that fails is over as failed", async (t) => {
    const place = await begun(t, { multi_turn: false });
    for (const [text, result, code] of [["fail", "FAIL acp error 5: no luck", null], ["die", "FAIL acp process exited (exit code 5) it broke", 5]] as const) {
      const entry = await place.over(await place.start("echo:one", text));
      assert.deepEqual([entry["activity"], entry["result"], entry["expired"], entry["process_exit_code"]], ["failed", result, true, code]);
    }
    assert.deepEqual(place.parts.places.all(), []);
  });

  test("may leave by itself", async (t) => {
    const place = await begun(t, { multi_turn: false, script: plays('say "RESULT: x"; over; exit') });
    for (let n = 0; n < 3; n += 1) {
      const entry = await place.over(await place.start("echo:one"));
      assert.deepEqual([entry["activity"], entry["result"], place.parts.places.all()], ["done", "x", []]);
      assert.ok([0, null].includes(entry["process_exit_code"] as number | null)); // It may still be about to.
    }
  });

  test("may be stopped, but not after its answer", async (t) => {
    const clock = new HandClock();
    const deaf = `trap '' TERM; ${SAYS.replaceAll('hang) say "on it"', 'hang) say "on it"; hear; id=$mine; over cancelled; nap').replace("; done", "; nap; done")}`;
    const place = await begun(t, { multi_turn: false, script: deaf }, { clock, speed: 5 });
    const sid = await place.start("echo:one", "hang");
    await until("it is on it", () => fs.existsSync(place.log(`${sid}.md`)));
    assert.equal((await place.moving(place.acp.stop(sid))).status, 200);
    assert.deepEqual([place.field(sid, "activity"), place.field(sid, "result")], ["done", "FAIL stopped"]);
    // This one has answered, and only its process does not end.
    const other = await place.start("echo:one", "x");
    await until("its clock has stopped", async () => {
      const spent = place.store.spent(other);
      await clock.advance(1);
      return place.store.spent(other) === spent;
    });
    assert.deepEqual([place.store.isRunning(other), place.said(other)], [true, "RESULT: x 1"]);
    assert.equal((await place.moving(place.acp.stop(other))).status, 200);
    assert.deepEqual([place.field(other, "activity"), place.field(other, "result"), place.field(other, "expired")], ["done", "x 1", true]);
    assert.deepEqual(place.lines("pids").map(Number).filter(alive), []);
  });
});

describe("the limit of a plugin", () => {
  const FULL = refused(429, "echo concurrency limit");

  test("counts its open sessions, within the limit for all", async (t) => {
    const place = await begun(t, { concurrent: 2 });
    place.install({}, "more");
    enable(place.folder, "echo", "more");
    const [first = "", second = ""] = [await place.start("echo:one"), await place.start("echo:two")];
    await Promise.all([place.over(first), place.over(second)]);
    assert.deepEqual(await place.ask("echo:one"), FULL); // Also an idle one has its place.
    await place.start("more:one");
    await place.acp.stop(first);
    await place.start("echo:one");
    await place.start("more:two");
    assert.deepEqual([await place.ask("more:one"), await place.ask("echo:one")], [refused(429, "acp concurrency limit"), FULL]);
  });

  test("holds for some that come at the same time", async (t) => {
    const place = await begun(t, { concurrent: 1 });
    const answers = await Promise.all(Array.from({ length: 4 }, () => place.ask("echo:one")));
    assert.deepEqual(answers.map(({ status }) => status).toSorted(), [200, 429, 429, 429]);
  });

  test("one of its own gives way, and none of others", async (t) => {
    const place = await begun(t, { concurrent: 1 });
    place.install({}, "more");
    enable(place.folder, "echo", "more");
    const other = await place.start("more:one", "fail");
    const failed = await place.start("echo:one", "fail");
    await Promise.all([place.over(other), place.over(failed)]);
    const last = await place.start("echo:one");
    await place.over(last);
    assert.deepEqual([place.acp.runs(other), place.acp.runs(failed), await place.ask("echo:one")], [true, false, FULL]);
    // Of those that have begun without a limit, one that gives way would not be enough.
    place.install();
    const more = [await place.start("echo:one", "fail"), await place.start("echo:two", "fail")];
    for (const sid of more) await place.over(sid);
    place.install({ concurrent: 2 });
    assert.deepEqual([await place.ask("echo:one"), more.every((sid) => place.acp.runs(sid))], [FULL, true]);
  });

  test("holds for a session that is opened again, too", async (t) => {
    const place = await begun(t, { concurrent: 1, script: plays('case $t in hang) say up;; *) say "RESULT: $t"; over;; esac', RESUMES) });
    const sid = await place.start("echo:one");
    await place.over(sid);
    const next = await place.start("echo:one", "hang"); // The first one can come back, so it has given way.
    assert.deepEqual([place.acp.runs(sid), await place.acp.send(sid, "x")], [false, FULL]);
    await place.acp.stop(next);
    assert.equal(await place.turn(sid, "again"), "again");
  });
});

describe("the files that a plugin hands back", () => {
  const FILES = `${HANDS}; ${plays('for f in $t; do case $f in hang) say up; continue 2;; /*) link "file://$f";; *) hand "$f";; esac; done; say "RESULT: $n"; over')}`;

  test("are in the entry of their turn", async (t) => {
    const place = await begun(t, { files: true, script: FILES });
    const sid = await place.start("echo:one", "a.png b.png");
    const here = place.files(sid);
    assert.deepEqual((await place.over(sid))["files"], [join(here, "a.png"), join(here, "b.png")]);
    assert.deepEqual([place.params("session/new")["_meta"], fs.statSync(here).mode & 0o777], [{ paihuo: { target: "one", permission: "work", files: here } }, 0o700]);
    assert.equal(await place.turn(sid, ""), "2");
    assert.deepEqual([place.field(sid, "files"), fs.readdirSync(here).toSorted()], [[], ["a.png", "b.png"]]);
    assert.equal(await place.turn(sid, `a.png ${place.registry}`), "3");
    assert.deepEqual([place.field(sid, "files"), place.told], [[join(here, "a.png")], [`${sid}: a file of the plugin is not listed`]]);
    // Those that came before a stop count.
    await place.acp.send(sid, "c.png hang");
    await until("it has handed it back", () => place.said(sid) === "up");
    assert.deepEqual([(await place.acp.stop(sid)).status, place.field(sid, "files")], [200, [join(here, "c.png")]]);
  });

  test("count only until its answer", async (t) => {
    const late = `${HANDS}; ${plays('hand early; over; say "after that"; hand late')}`;
    const place = await begun(t, { files: true, script: late });
    const sid = await place.start("echo:one");
    await place.over(sid);
    await until("the late one is refused", () => place.told.length > 0);
    assert.deepEqual([place.field(sid, "files"), place.told.length], [[join(place.files(sid), "early")], 1]);
  });

  test("are nothing if its manifest does not say so", async (t) => {
    const place = await begun(t, { script: FILES });
    const sid = await place.start("echo:one", place.registry);
    assert.deepEqual([(await place.over(sid))["files"], place.told, fs.existsSync(join(place.folder, "logs/files"))], [[], [], false]);
    assert.deepEqual(place.params("session/new")["_meta"], { paihuo: { target: "one", permission: "work" } });
  });

  test("have the same folder in each process of a session, and what is repeated does not count", async (t) => {
    for (const [way, can] of [["resume", RESUMES], ["load", '{"loadSession": true}']] as const) {
      const script = `${HANDS}; ${plays('for f in $t; do hand "$f"; done; say "RESULT: $n"; over', can).replace("*) result '{}'", "*) hand old; say old; result '{}'")}`;
      const place = await begun(t, { files: true, script });
      const sid = await place.start("echo:one", "a.png");
      await place.over(sid);
      await place.acp.stop(sid);
      assert.equal(await place.turn(sid, "b.png"), "1");
      const here = place.files(sid);
      assert.deepEqual([place.field(sid, "files"), place.told, fs.existsSync(join(here, "old"))], [[join(here, "b.png")], [], true]);
      assert.deepEqual(place.params(`session/${way}`), { cwd: join(place.folder, "workspace"), mcpServers: [], _meta: { paihuo: { target: "one", permission: "work", files: here } }, sessionId: "c-1" });
      await place.acp.stop(sid);
      place.install({ files: true, script: "exit 3" });
      const { status, body } = await place.acp.send(sid, "x");
      assert.deepEqual([status, body["error"], fs.readdirSync(here).toSorted()], [502, "acp reopen failed", ["a.png", "b.png", "old"]]);
    }
  });
});

describe("a conversation that goes on", () => {
  const { SESSION_STAYS: note } = cliVectors.words;

  test("has the plugin as it is now", async (t) => {
    const script = plays('say "RESULT: $t"; over', RESUMES);
    const place = await begun(t, { script, accepts: ["model", "effort"] });
    const sid = await place.start("echo:one", "x", { model: "m", effort: "e" });
    await place.over(sid);
    assert.deepEqual(await place.acp.stop(sid), { status: 200, body: { ...FINE, note } });
    place.install({ script, accepts: ["effort"], version: "2" });
    enable(place.folder, { name: "echo", permission: "readonly" });
    assert.equal(await place.turn(sid, "y"), "y");
    assert.deepEqual(place.params("session/resume")["_meta"], { paihuo: { target: "one", permission: "readonly", effort: "e" } });
    assert.deepEqual(["plugin", "permission", "model"].map((name) => place.field(sid, name)), ["echo 2", "readonly", "m"]);
    await place.acp.stop(sid);
    const before = JSON.stringify([...(place.store.get(sid) ?? [])]);
    for (const [change, answer] of [
      [() => place.install({ script, multi_turn: false }), CANNOT],
      [() => place.install({ script, targets: ["two"] }), refused(410, "acp target is gone")],
      [() => place.install({ script, version: "" }), { status: 400, body: { error: "plugin cannot be used", stderr: "version must be a text of 1 to 40 characters" } }],
      [() => enable(place.folder), refused(410, "acp target is gone")],
    ] as const) {
      change();
      assert.deepEqual(await place.acp.send(sid, "x"), answer);
      assert.deepEqual(await place.acp.stop(sid), { status: 200, body: FINE }); // Without the note.
    }
    assert.equal(JSON.stringify([...(place.store.get(sid) ?? [])]), before);
  });

  test("an update does not disturb a session that is open", async (t) => {
    const place = await begun(t);
    const sid = await place.start("echo:one", "x");
    await place.over(sid);
    fs.rmSync(join(place.folder, "plugins"), { recursive: true });
    enable(place.folder);
    assert.equal(await place.turn(sid, "y"), "y 2");
  });
});

test("a full disk when a turn of a plugin ends: its place is free, and the end is written later", async (t) => {
  let isFull = false;
  const disk = async (path: string, text: string): Promise<void> => {
    if (isFull) throw full();
    await replaceFile(path, text);
  };
  const place = await begun(t, { multi_turn: false, concurrent: 1, script: plays('while [ ! -e "$here/go" ]; do sleep 0.02; done; say "RESULT: x"; over') }, { disk });
  const sid = await place.start("echo:one");
  isFull = true;
  fs.writeFileSync(join(place.folder, "go"), "");
  assert.equal((await place.over(sid))["activity"], "done");
  isFull = false;
  await place.start("echo:one");
  await until("it is on the disk", () => /"activity": "done",\s+"result": "x"/.test(place.readRegistry()));
});
