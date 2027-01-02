import assert from "node:assert/strict";
import * as fs from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { archive } from "../src/core/archive.ts";
import { Core } from "../src/core/core.ts";
import type { Answer, Caller, CoreParts, WaitQuestion } from "../src/core/core.ts";
import { Store } from "../src/core/store.ts";
import { writeJson } from "../src/os/json.ts";
import { lockLog } from "../src/os/lock.ts";
import { Queue } from "../src/os/queue.ts";
import { idleCli, nobody, shell, writeTargets } from "./cli-help.ts";
import { coreVectors, installation, logFiles } from "./core-help.ts";
import type { FolderVector } from "./core-help.ts";
import { like, python, until } from "./help.ts";

const me: Caller = { hop: false, may: "all", gone: new AbortController().signal };
const HOME = coreVectors.home;
const full = (): Error => Object.assign(new Error("ENOSPC"), { code: "ENOSPC", errno: -28 });
const ENDED = { expired: true, settled: true, activity: "done", result: "fine" };

async function begun(t: TestContext, registry: string | object | null, logs = {}, more: Partial<CoreParts> = {}) {
  const place = installation(t, registry, logs);
  const { folder, clock, say } = place;
  const core = await Core.prepare({ folder, home: HOME, keepDays: 0, clock, say, ...more });
  await core.begin();
  t.after(() => core.end());
  return { ...place, core };
}

function rowsIn(answer: Answer): { readonly sid: string }[] {
  return (JSON.parse(String(answer.body["stdout"])) as { sessions: { sid: string }[] }).sessions;
}

/** What a /wait asks for. The words of its fields are tried in questions.test.ts. */
function questionOf(fields: Readonly<Record<string, string | number>>): WaitQuestion {
  const { sid, sids, run = "", summary } = fields;
  const timeout = Number(fields["timeout"] ?? 120);
  if (sid !== undefined) return { sid: String(sid).trim(), timeout };
  if (sids === undefined) return { run: String(run), timeout, summary: summary === undefined ? null : summary === 1 };
  return { sids: String(sids).split(",").map((one) => one.trim()), timeout, summary: summary !== "no" };
}

/** What a request to the Python version asks for, as a call. */
function called(core: Core, [what, fields = {}]: FolderVector["answers"][number]["call"]): Promise<Answer> {
  const { limit = null, offset = 0, extract = "" } = fields;
  const sid = String(fields["sid"] ?? "");
  const page = { limit: limit === null ? null : Number(limit), offset: Number(offset) };
  switch (what) {
    case "sessions":
    case "pending":
    case "targets":
      return core[what](me);
    case "show":
      return core.show(me, { sid, ...page, extract: String(extract) });
    case "archive":
      return core.archive(me, sid);
    case "wait":
      return core.wait(me, questionOf(fields));
    default:
      return core.resume(me, what === "resume" ? "resume" : "restart", sid);
  }
}

describe("every answer is that of the Python version", () => {
  for (const vector of coreVectors.folders) {
    test(vector.name, async (t) => {
      const place = installation(t, vector.registry, logFiles(vector.logs));
      fs.writeFileSync(join(place.folder, "cli-targets.json"), '[{"name": "codex", "cmd": "codex", "extract": "last-line"}]');
      const { folder, clock, say } = place;
      const core = await Core.prepare({ folder, home: HOME, keepDays: 0, clock, say });
      await core.begin();
      for (const { call, status, body } of vector.answers) {
        const asked = called(core, call);
        if (call[0] === "wait") await clock.advance(1000); // Some are never over.
        const answer = await asked;
        const text = like(body, writeJson(answer.body));
        assert.deepEqual([answer.status, text], [status, body], JSON.stringify(call));
      }
      await core.end();
      assert.equal(place.readRegistry(), vector.after);
    });
  }
});

describe("the start", () => {
  test("makes the files that are missing, private", async (t) => {
    const { folder } = installation(t, null);
    fs.rmdirSync(join(folder, "logs"));
    const core = await Core.prepare({ folder, home: HOME, keepDays: 0 });
    const names = ["a2a-targets.json", "acp-targets.json", "cli-targets.json", "logs", "nodes.json", "plugins.json"];
    assert.deepEqual(fs.readdirSync(folder).sort(), names); // No session is touched before the port is ours.
    await core.begin();
    await core.end();
    assert.deepEqual(fs.readdirSync(folder).sort(), [...names, "registry.json"].sort());
    const modes = fs.readdirSync(folder).map((name) => fs.statSync(join(folder, name)).mode & 0o777);
    assert.deepEqual(modes, [0o600, 0o600, 0o600, 0o700, 0o600, 0o600, 0o600]);
  });

  test("tells of a token that is in the wrong place", async (t) => {
    const { folder, say, said } = installation(t, null);
    fs.writeFileSync(join(folder, "a2a-targets.json"), '[{"name": "far", "url": "https://x.example", "token": "s3cret"}]');
    await Core.prepare({ folder, home: HOME, keepDays: 0, say });
    assert.equal(said.length, 1);
    assert.match(said[0] ?? "", /^a2a target 'far' is ignored: a token does not belong in the file/);
  });

  test("a question that comes too early waits for it", async (t) => {
    const { folder, clock, say } = installation(t, { sessions: { "cli-1": { kind: "cli", at: "x" } } });
    const core = await Core.prepare({ folder, home: HOME, keepDays: 0, clock, say });
    let answered = false;
    const early = core.sessions(me).finally(() => (answered = true));
    assert.deepEqual(await core.counts(), { acp: 0, cli: 0, a2a: 0, plugins: 0, nodes: 0 }); // For /health, which does not wait.
    await new Promise((resolve) => setTimeout(resolve, 20));
    assert.equal(answered, false);
    await core.begin();
    assert.match(String((await early).body["stdout"]), /"sid": "cli-1"/);
    await core.end();
  });

  test("may be given up, and then nobody waits for it", async (t) => {
    const { folder, clock, say, said } = installation(t, { sessions: { "cli-1": { kind: "cli", at: "x" } } });
    const { promise, resolve } = Promise.withResolvers<void>();
    const core = await Core.prepare({ folder, home: HOME, keepDays: 3, clock, say, disk: () => promise });
    const beginning = core.begin();
    const early = [core.sessions(me), core.archive(me, "cli-1")];
    await new Promise((resolve) => setTimeout(resolve, 20));
    core.giveUp();
    const stopping = { status: 503, body: { error: "paihuo is stopping" } };
    assert.deepEqual(await Promise.all([...early, core.sessions(me)]), [stopping, stopping, stopping]);
    await core.end();
    resolve();
    await beginning;
    assert.deepEqual([(await core.sessions(me)).status, said], [503, []]);
  });

  test("fails if the disk takes nothing, and nobody waits for ever", async (t) => {
    const { folder, clock, say } = installation(t, null);
    let tries = 0;
    const disk = (): Promise<void> => {
      tries += 1;
      return Promise.reject(full());
    };
    const core = await Core.prepare({ folder, home: HOME, keepDays: 0, clock, say, disk });
    const early = assert.rejects(core.sessions(me), { code: "ENOSPC" });
    await assert.rejects(core.begin(), { code: "ENOSPC" });
    await early;
    const before = tries;
    await clock.advance(60_000); // A timer that is left would keep the program from ending.
    assert.equal(tries, before);
    await core.end();
  });

  test("removes old sessions before the first answer", async (t) => {
    const at = "2026-12-01T00:00:00Z";
    const { core } = await begun(t, { sessions: { "cli-old": { ...ENDED, kind: "cli", at } } }, {}, { keepDays: 3 });
    assert.equal((await core.show(me, { sid: "cli-old", limit: null, offset: 0, extract: "" })).status, 404);
  });
});

test("whoever waits for a turn when paihuo ends is told so", async (t) => {
  // An entry of an old version: it says that it runs, but nobody will ever say more.
  const { core } = await begun(t, { sessions: { "cli-1": { ...ENDED, kind: "cli", activity: "processing" } } });
  const asked = core.wait(me, { sid: "cli-1", timeout: 600 });
  await new Promise((resolve) => setTimeout(resolve, 20));
  core.giveUp();
  assert.deepEqual(await asked, { status: 503, body: { error: "paihuo is stopping" } });
});

test("every answer has the time that a running turn has taken so far", async (t) => {
  const { core, clock, folder } = await begun(t, null, {}, { environment: process.env });
  writeTargets(folder, [shell("waits", "while [ ! -e ../go ]; do sleep 0.02; done; echo over")]);
  const task = { target: "cli:waits", text: "x", report: false, run: null, folder: null, model: null, effort: null };
  const sid = String((await core.start(me, task)).body["sid"]);
  await clock.advance(260);
  const page = { sid, limit: null, offset: 0 };
  const waits = [core.wait(me, { sid, timeout: 1 }), core.wait(me, { sids: [sid], timeout: 1, summary: true })];
  await clock.advance(1000);
  const shows = ["", "result"].map((extract) => core.show(me, { ...page, extract }));
  for (const { body } of await Promise.all([...waits, ...shows, core.sessions(me)])) {
    assert.match(writeJson(body), /duration_sec\\*": 1\.3,/);
  }
  fs.writeFileSync(join(folder, "go"), ""); // It has to end by itself: the clock does not move for a signal.
  const { body } = await core.wait(me, { sid, timeout: 1 });
  assert.match(writeJson(body), /"activity": "done", .*"duration_sec": 1\.3,/);
});

test("nobody is told of the end of a turn as long as a crash could still undo it", async (t) => {
  let [writes, isFull, wait] = [0, false, Promise.resolve()];
  const disk = async (): Promise<void> => {
    writes += 1;
    await wait;
    if (isFull) throw full();
  };
  const { core, folder } = await begun(t, null, {}, { environment: process.env, disk });
  writeTargets(folder, [shell("waits", "while [ ! -e ../go ]; do sleep 0.02; done; rm ../go; echo over")]);
  const task = { target: "cli:waits", text: "x", report: false, run: null, folder: null, model: null, effort: null };
  // If the disk refuses it, there is nothing to wait for.
  for (const isRefused of [false, true]) {
    const sid = String((await core.start(me, task)).body["sid"]);
    const { promise, resolve } = Promise.withResolvers<void>();
    const before = writes;
    [wait, isFull] = [promise, isRefused];
    fs.writeFileSync(join(folder, "go"), "");
    await until("the end is being written", () => writes > before);
    const page = { sid, limit: null, offset: 0 };
    const asked = [core.sessions(me), core.pending(me), ...["", "result"].map((extract) => core.show(me, { ...page, extract }))];
    let told = 0;
    for (const answer of asked) void answer.then(() => (told += 1));
    await new Promise((resolve) => setTimeout(resolve, 100));
    const early = told;
    resolve();
    const [sessions, , , conclusion] = await Promise.all(asked);
    isFull = false;
    assert.equal(early, 0);
    assert.match(String(sessions?.body["stdout"]), /"activity": "done"/);
    assert.equal(conclusion?.body["result"], "over");
  }
});

test("only a caller who may do everything gets an answer", async (t) => {
  const { core } = await begun(t, { sessions: { "cli-1": { ...ENDED, kind: "cli" } } });
  for (const may of [{ inbox: "x" }, { artifact: "x" }] as const) {
    const other: Caller = { ...me, may };
    const answers = await Promise.all([
      core.targets(other),
      core.sessions(other),
      core.pending(other),
      core.show(other, { sid: "cli-1", limit: null, offset: 0, extract: "" }),
      core.archive(other, "cli-1"),
      core.wait(other, { sid: "cli-1", timeout: 1 }),
      core.resume(other, "resume", "cli-1"),
      core.island(other, { what: "usage" }),
      core.transcript(other, new Map([["sid", "cli-1"]])),
    ]);
    for (const { status, body } of answers) assert.deepEqual([status, body], [403, { error: "not allowed" }]);
  }
  assert.match(String((await core.sessions(me)).body["stdout"]), /cli-1/);
});

test("Vibe Island is looked for in the folder of the user", async (t) => {
  for (const [home, path] of [["/home/me", "/home/me"], ["/home/me/", "/home/me"], ["/it's", "/it's"]] as const) {
    const { core } = await begun(t, null, {}, { home });
    const quote = path.includes("'") ? '"' : "'";
    const stderr = `[Errno 2] No such file or directory: ${quote}${path}/.vibe-island/bin/island${quote}`;
    assert.deepEqual(await core.island(me, { what: "usage" }), { status: 200, body: { exit_code: 127, stdout: "", stderr } });
  }
});

test("without a sid there is no answer", async (t) => {
  const { core } = await begun(t, null);
  for (const sid of ["", " \u3000"]) {
    const shown = core.show(me, { sid, limit: null, offset: 0, extract: "" });
    for (const answer of await Promise.all([shown, core.archive(me, sid), core.resume(me, "resume", sid)])) {
      assert.deepEqual(answer, { status: 400, body: { error: "sid required" } });
    }
  }
});

describe("archive", () => {
  const entry = (kind: string, more = {}) => ({ ...ENDED, target: `${kind}:x`, kind, at: "2026-12-24T01:02:03Z", ...more });

  test("a session is archived when that is on the disk, or not at all", async (t) => {
    let isFull = false;
    const texts: string[] = [];
    const disk = async (_path: string, text: string): Promise<void> => {
      if (isFull) throw full();
      texts.push(text);
    };
    const { core } = await begun(t, { sessions: { "cli-1": entry("cli") } }, {}, { disk });
    const rows = async (): Promise<number> => rowsIn(await core.sessions(me)).length;
    isFull = true;
    await assert.rejects(core.archive(me, "cli-1"), { code: "ENOSPC" }); // The ingress makes a 500 of it.
    assert.equal(await rows(), 1);
    isFull = false;
    assert.equal((await core.archive(me, "cli-1")).status, 200);
    assert.equal(await rows(), 0);
    assert.match(texts.at(-1) ?? "", /"archived": true/);
  });

  test("it says so if a command from before a restart still runs", async (t) => {
    const place = await begun(t, { sessions: { "cli-1": entry("cli"), "cli-2": entry("cli", { target: "cli:y" }) } });
    const args = { args: ["{session}"], new: ["{id}"], resume: ["{id}"] };
    const target = { name: "x", cmd: "x", extract: "last-line" };
    // As in Python: a target that cannot go on answers as it always did.
    const targets = [{ ...target, ...args }, { ...target, name: "y" }];
    fs.writeFileSync(join(place.folder, "cli-targets.json"), JSON.stringify(targets));
    for (const sid of ["cli-1", "cli-2"]) {
      const lock = await lockLog(place.log(`${sid}.md`));
      assert.ok(lock);
      const { status, body } = await place.core.archive(me, sid);
      const note = "the command still runs since before paihuo restarted; it cannot be stopped here";
      const rest = { exit_code: 0, stdout: "", stderr: "" };
      assert.deepEqual([status, body], [200, sid === "cli-1" ? { ...rest, note } : rest]);
      await lock.release();
      assert.deepEqual((await place.core.archive(me, sid)).body, rest);
    }
  });

  test("an old agent gets ten seconds to leave", async (t) => {
    const sessions = { "acp-1": entry("acp", { session: "s" }), "acp-2": entry("acp") };
    const { core, log, clock } = await begun(t, { sessions });
    const locks = await Promise.all(["acp-1", "acp-2"].map((sid) => lockLog(log(`${sid}.stderr.log`))));
    assert.ok(locks[0] && locks[1]);
    // As in Python: only one that can be opened again has to be gone.
    assert.equal("note" in (await core.archive(me, "acp-2")).body, false);
    await locks[1].release();

    /** Lets time pass until there is an answer. Returns whether it has a note, and the seconds. */
    const noted = async (meanwhile: (sec: number) => Promise<void>): Promise<[boolean, number]> => {
      const began = clock.now();
      let answer: Answer | undefined;
      void core.archive(me, "acp-1").then((given) => (answer = given));
      while (answer === undefined && clock.now() - began < 60_000) {
        // On Linux a look at a lock starts a program, and that may take its time.
        await new Promise((resolve) => setTimeout(resolve, clock.now() - began < 3000 ? 5 : 60));
        await clock.advance(200);
        await meanwhile((clock.now() - began) / 1000);
      }
      return ["note" in (answer?.body ?? {}), (clock.now() - began) / 1000];
    };
    const [stays, after] = await noted(async () => undefined);
    assert.ok(stays && after >= 10, `${after} s`);
    const lock = locks[0];
    const [stillThere, left] = await noted(async (sec) => {
      if (sec >= 2) await lock.release();
    });
    assert.ok(!stillThere && left >= 2 && left < 10, `${left} s`);
  });

  test("an open question of a remote agent is closed, and its log says so", async (t) => {
    const note = "[paihuo: the remote agent did not confirm that it stopped]\n";
    const asks = entry("a2a", { attention: "input-required", expired: false, remote: { task: "t", open: true } });
    // What many line ends before the last word are to a pattern, a clean-up of seconds should not be.
    const logs = { "a2a-1.md": "Which one?\n\n", "a2a-2.md": `${"\n".repeat(1_500_000)}x`, "a2a-3.md": "" };
    const sessions = { "a2a-1": asks, "a2a-2": asks, "a2a-3": asks, "a2a-4": asks };
    const { core, log, readRegistry } = await begun(t, { sessions }, logs);
    fs.mkdirSync(log("a2a-4.md")); // Nothing can be written here, and it is archived all the same.
    // No copy is made on the way: after a crash it would stay, for no clean-up knows its name.
    fs.mkdirSync(log("a2a-1.md.tmp"));
    for (const n of [1, 2, 3, 4]) assert.equal((await core.archive(me, `a2a-${n}`)).status, 200);
    const read = (n: number): string => fs.readFileSync(log(`a2a-${n}.md`), "utf8");
    assert.deepEqual([read(1), read(2).slice(-note.length - 2), read(3)], [`Which one?\n${note}`, `x\n${note}`, note]);
    assert.deepEqual(rowsIn(await core.pending(me)), []);
    assert.doesNotMatch(readRegistry(), /"open": true/);
  });

  test("one that the clean-up is removing is gone already", async (t) => {
    const asks = entry("a2a", { attention: "input-required", expired: true, removed: true, remote: { task: "t", open: true } });
    const { core, log, readRegistry } = await begun(t, { sessions: { "a2a-1": asks } });
    const before = readRegistry();
    assert.deepEqual(await core.archive(me, "a2a-1"), { status: 404, body: { error: "sid not found" } });
    assert.deepEqual([fs.existsSync(log("a2a-1.md")), readRegistry()], [false, before]);
  });

  test("two at once, and one that is gone when its turn comes", async (t) => {
    const place = await begun(t, { sessions: { "cli-1": entry("cli"), "cli-2": entry("cli") } });
    const both = await Promise.all([place.core.archive(me, "cli-1"), place.core.archive(me, "cli-1")]);
    assert.deepEqual(both.map(({ status }) => status), [200, 200]);

    const { registry, clock, say } = place;
    const store = await Store.open(registry, { clock, say });
    const queue = new Queue();
    const parts = { store, acp: nobody, a2a: nobody, cli: idleCli(place, store, queue), queue };
    const before = queue.run("cli-2", async () => store.remove(new Set(["cli-2"]))); // Such as the clean-up.
    assert.deepEqual(await archive(parts, "cli-2"), { status: 404, body: { error: "sid not found" } });
    await before;
  });
});

test("Python writes, the new version reads and archives, Python reads again: nothing is lost", async (t) => {
  // What paihuo.py makes of the file, before and after. Only its functions: no server and no agent.
  const script = `
import contextlib, importlib.util, io, json, os, shutil, sys
folder, root = sys.argv[1:]
os.environ["HOME"] = "/nonexistent/home"
path = os.path.join(folder, "paihuo.py")
shutil.copy(os.path.join(root, "paihuo.py"), path)
shutil.copy(os.path.join(root, "paihuo_platform.py"), os.path.join(os.path.dirname(path), "paihuo_platform.py"))
spec = importlib.util.spec_from_file_location("paihuo_there_and_back", path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
with contextlib.redirect_stderr(io.StringIO()):
    mod.recover_sessions()
    first = mod.load_registry()
    mod.record_dispatch("cli-py", "cli:x", "r", {"kind": "cli", "activity": "done", "later": {"x": [1.0, None]}})
    mod.recover_sessions()
print(json.dumps([first, mod.exec_sessions()[1]["stdout"]], ensure_ascii=False))`;
  const root = join(import.meta.dirname, "..", "..");
  const kinds = coreVectors.folders[0];
  assert.ok(kinds);
  const place = installation(t, kinds.registry, logFiles(kinds.logs));
  const parts = { folder: place.folder, home: HOME, keepDays: 0, clock: place.clock, say: place.say };
  python(script, place.folder, root);
  const byPython = place.readRegistry();

  const core = await Core.prepare(parts);
  await core.begin();
  await core.archive(me, "cli-py");
  const ours = await core.sessions(me);
  await core.end();
  // The new session is the last one, and nothing else is different.
  const end = '"settled": true\n    }\n  }\n}\n';
  assert.ok(byPython.endsWith(end));
  const changed = `${byPython.slice(0, -end.length)}"settled": true,\n      "archived": true\n    }\n  }\n}\n`;
  assert.equal(place.readRegistry(), changed);

  const [again, rows] = JSON.parse(python(script, place.folder, root)) as [object, string];
  assert.deepEqual(again, JSON.parse(changed));
  // The third start has added its session again, and all others are the same for both.
  const others = (stdout: string) => rowsIn({ status: 200, body: { stdout } }).filter(({ sid }) => sid !== "cli-py");
  assert.deepEqual(others(rows), others(String(ours.body["stdout"])));
});

test("whatever stands for true hides a session", async (t) => {
  const archived = [true, 1, "yes", false, 0, "", null];
  const entries = archived.map((given, n) => [`cli-${n}`, { ...ENDED, kind: "cli", archived: given }]);
  const { core } = await begun(t, { sessions: Object.fromEntries(entries) });
  assert.deepEqual(rowsIn(await core.sessions(me)).map(({ sid }) => sid), ["cli-6", "cli-5", "cli-4", "cli-3"]);
});

test("after the end nothing is removed any more", async (t) => {
  const old = { ...ENDED, kind: "cli", at: "2026-12-22T00:00:00Z" };
  const { core, clock, log, readRegistry } = await begun(t, { sessions: { "cli-1": old } }, { "cli-1.md": "x" }, { keepDays: 3 });
  assert.match(readRegistry(), /cli-1/); // It has some hours left.
  fs.utimesSync(log("cli-1.md"), 0, 0);
  await core.end();
  await clock.advance(5 * 86_400_000);
  await new Promise((resolve) => setTimeout(resolve, 30));
  assert.match(readRegistry(), /cli-1/);
});

test("a conversation in a file goes with its session, and one without a session after the same time", async (t) => {
  const sessions = { "cli-1": { ...ENDED, kind: "cli", at: "2026-12-22T00:00:00Z" } };
  const { core, clock, folder, log } = await begun(t, { sessions }, { "cli-1.md": "x" }, { keepDays: 3 });
  const id = "11111111-2222-4333-8444-555555555555";
  const home = join(folder, "home");
  fs.mkdirSync(join(home, ".claude/projects/x"), { recursive: true });
  const line = { type: "user", uuid: "1", parentUuid: null, message: { role: "user", content: "Hello" } };
  fs.writeFileSync(join(home, ".claude/projects/x", `${id}.jsonl`), JSON.stringify(line));
  fs.writeFileSync(join(folder, "cli-targets.json"), '[{"name": "claude", "cmd": "claude", "extract": "last-line"}]');
  const other = await Core.prepare({ folder, home, keepDays: 0, clock });
  await other.begin();
  t.after(() => other.end());
  const [one, two] = [new Map([["sid", "cli-1"]]), new Map([["target", "cli:claude"], ["native_id", id]])];
  const paths = [await core.transcript(me, one), await other.transcript(me, two)].map(({ body }) => String(body["path"]));
  const left = (): boolean[] => paths.map((path) => fs.existsSync(path));
  assert.equal((await core.archive(me, "cli-1")).status, 200);
  assert.deepEqual(left(), [true, true]);
  fs.utimesSync(log("cli-1.md"), 0, 0);
  // Both files are of today, and the clock of this test may be behind it.
  const today = clock.date() / 1000;
  for (const path of paths) fs.utimesSync(path, today, today);
  const began = clock.now();
  const daysUntilGone = async (index: number): Promise<number> => {
    await until("a file is gone", async () => {
      await clock.advance(3_600_000);
      return !left()[index];
    });
    return (clock.now() - began) / 86_400_000;
  };
  assert.ok((await daysUntilGone(0)) < 2);
  assert.deepEqual(left(), [false, true]);
  assert.ok((await daysUntilGone(1)) >= 3);
});

test("the end writes what is left", async (t) => {
  const { core, readRegistry } = await begun(t, { sessions: { "cli-1": { ...ENDED, kind: "cli" } } });
  const answer = core.archive(me, "cli-1");
  await core.end();
  assert.equal((await answer).status, 200);
  assert.match(readRegistry(), /"archived": true/);
});
