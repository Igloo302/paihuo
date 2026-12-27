import assert from "node:assert/strict";
import * as fs from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import { Handoffs } from "../src/core/handoffs.ts";
import { Logs } from "../src/core/logs.ts";
import { Plugins } from "../src/core/plugins.ts";
import { Targets } from "../src/core/targets.ts";
import { Transcripts } from "../src/core/transcript.ts";
import { entryOf } from "./core-help.ts";
import { enable } from "./plugin-help.ts";
import { ClaudeCode, Codex, FULL, ID, OTHER_ID, beforeRead, claudePath, codexPath, cover, installed, me, words } from "./transcript-help.ts";
import type { Given, Installed } from "./transcript-help.ts";

const root = process.getuid?.() === 0;
const NATIVE = { target: "cli:claude", native_id: ID };
const ENTRY = { at: "2026-12-24T01:02:03Z", activity: "done", result: "fine", expired: true, settled: true, preview: "Hello" };
const cli = (target: string, more: object = {}) => ({ ...ENTRY, target: `cli:${target}`, kind: "cli", ...more });
const LOG_ONLY = "this is only its latest turn, from the log of paihuo";

function talk(...said: readonly string[]): ClaudeCode {
  const one = new ClaudeCode();
  said.forEach((text, index) => (index % 2 === 0 ? one.user(text) : one.says(text)));
  return one;
}

/** An installation in which this conversation of Claude Code is there. */
async function withTalk(t: TestContext, ...said: readonly string[]): Promise<Installed & { readonly file: string }> {
  const place = await installed(t, { "cli-1": cli("claude", { session: ID }) }, { "cli-1.md": "Hello yourself.\n" });
  return { ...place, file: place.put(claudePath(), talk(...said).text()) };
}

function refused({ status, body }: Given): readonly [number, unknown] {
  assert.deepEqual(Object.keys(body), ["error"]);
  return [status, body["error"]];
}

describe("a conversation that somebody names", () => {
  test("becomes a file, and the answer says where it is and no more", async (t) => {
    const place = await withTalk(t, "Hello", "Hello yourself.");
    const { status, body, handoff } = await place.ask(NATIVE);
    const path = join(place.folder, "handoffs", `${handoff.id}.raw.json`);
    const { fingerprint, bytes, ...rest } = body;
    assert.deepEqual([status, rest], [200, {
      id: handoff.id, target: "cli:claude", coverage: "full", reason: null, path, turn_count: 2, reused: false,
    }]);
    assert.match(String(fingerprint), /^[0-9a-f]{64}$/);
    assert.equal(bytes, fs.statSync(path).size);
    assert.deepEqual([handoff.source, handoff.files], [
      { target: "cli:claude", kind: "cli", sid: null, native_id: ID, url: null, node: null, path: place.file },
      [],
    ]);
    assert.equal(handoff.extracted_at, new Date(place.clock.date()).toISOString().replace(/\.\d+/, ""));
    assert.deepEqual([fs.statSync(path).mode & 0o777, fs.statSync(join(path, "..")).mode & 0o777], [0o600, 0o700]);
  });

  test("by the sid of a session, or by its own id, also of another target with the same program", async (t) => {
    const sessions = {
      "cli-1111-1": cli("claude", { session: ID }),
      "cli-2222": cli("my-reviewer", { session: ID, archived: true }),
      "cli-3333": cli("codex", { session: OTHER_ID }),
    };
    const place = await installed(t, sessions);
    place.put(claudePath(), talk("Hello", "Hello yourself.").text());
    const thread = new Codex();
    thread.turn("Hello", "Hello yourself.");
    place.put(codexPath(OTHER_ID), thread.text());
    const said = ["user: Hello", "assistant: Hello yourself."];
    for (const [fields, target, sid] of [
      [{ sid: "cli-1111-1" }, "cli:claude", "cli-1111-1"],
      [{ sid: " cli-11 " }, "cli:claude", "cli-1111-1"],
      [{ sid: "cli-2222", target: null, native_id: null }, "cli:my-reviewer", "cli-2222"],
      [{ sid: "cli-3333", more: 1 }, "cli:codex", "cli-3333"],
      [{ target: " cli:my-reviewer ", native_id: ` ${ID.toUpperCase()} ` }, "cli:my-reviewer", null],
      [{ target: "cli:codex", native_id: OTHER_ID, sid: null }, "cli:codex", null],
    ] as const) {
      const { status, handoff } = await place.ask(fields);
      assert.deepEqual([status, words(handoff), cover(handoff)], [200, said, FULL], JSON.stringify(fields));
      const { target: of, sid: from, native_id: native } = handoff.source;
      assert.deepEqual([of, from, native], [target, sid, target === "cli:codex" ? OTHER_ID : ID]);
      assert.equal(handoff.id.startsWith(sid === null ? "ho_" : `ho_${sid}_`), true);
    }
    assert.equal(place.handoffs().length, 5); // Whoever has asked with fewer characters gets the same.
    const [one, other] = [await place.ask(NATIVE), await place.ask({ ...NATIVE, target: "cli:my-reviewer" })];
    assert.deepEqual([one.handoff.source["target"], other.handoff.source["target"]], ["cli:claude", "cli:my-reviewer"]);
  });

  test("nothing else is opened, and nothing of it is changed", { skip: root }, async (t) => {
    const place = await withTalk(t, "Hello", "Hello yourself.");
    const other = place.put(claudePath(OTHER_ID), "somebody else's");
    const sealed = place.put(claudePath(OTHER_ID, "-sealed"), "x");
    fs.chmodSync(other, 0);
    fs.chmodSync(join(sealed, ".."), 0);
    fs.chmodSync(place.file, 0o400);
    const before = fs.statSync(place.file);
    const names = fs.readdirSync(place.home, { recursive: false });
    assert.equal((await place.ask(NATIVE)).status, 200);
    const after = fs.statSync(place.file);
    assert.deepEqual([after.mtimeMs, after.ctimeMs, after.size], [before.mtimeMs, before.ctimeMs, before.size]);
    assert.deepEqual(fs.readdirSync(place.home, { recursive: false }), names);
  });

  test("two files with one id: the one written last, and it says so", async (t) => {
    const place = await withTalk(t, "old", "one");
    const newer = place.put(claudePath(ID, "-y"), talk("new", "one").text());
    fs.utimesSync(place.file, 1000, 1000);
    const { handoff } = await place.ask(NATIVE);
    assert.deepEqual([words(handoff), handoff.source["path"]], [["user: new", "assistant: one"], newer]);
    assert.deepEqual(cover(handoff), ["partial", "there are 2 files with this id, and only the one written last was read"]);
  });
});

describe("a second time", () => {
  test("an unchanged conversation is not read again", { skip: root }, async (t) => {
    const place = await withTalk(t, "Hello", "Hello yourself.");
    const first = await place.ask(NATIVE);
    fs.chmodSync(place.file, 0); // Its size and time can be asked for, but it cannot be opened.
    const second = await place.ask(NATIVE);
    assert.deepEqual([second.status, second.body], [200, { ...first.body, reused: true }]);
    assert.equal(place.handoffs().length, 1);
    fs.rmSync(String(first.body["path"]));
    assert.equal((await place.ask(NATIVE)).status, 502);
    fs.chmodSync(place.file, 0o600);
    assert.deepEqual((await place.ask(NATIVE)).body, first.body);
  });

  test("one that has gone on is a new file, and the old one stays", async (t) => {
    const place = await withTalk(t, "Hello", "Hello yourself.");
    const first = await place.ask(NATIVE);
    fs.writeFileSync(place.file, talk("Hello", "Hello yourself.", "And now?").text());
    const second = await place.ask(NATIVE);
    assert.equal(second.body["reused"], false);
    assert.notEqual(second.body["fingerprint"], first.body["fingerprint"]);
    assert.notEqual(second.body["path"], first.body["path"]);
    assert.equal(place.handoffs().length, 2);
    fs.utimesSync(place.file, 5000, 5000); // The same words again.
    const third = await place.ask(NATIVE);
    assert.deepEqual(third.body, { ...second.body, reused: true });
  });

  test("one of which nothing but its surroundings has changed is the same file", async (t) => {
    const place = await withTalk(t, "Hello", "Hello yourself.");
    const first = await place.ask(NATIVE);
    const beside = `${JSON.stringify({ type: "last-prompt", lastPrompt: "x" })}\n`;
    for (const _ of [1, 2, 3]) {
      fs.appendFileSync(place.file, beside);
      assert.deepEqual((await place.ask(NATIVE)).body, { ...first.body, reused: true });
    }
    fs.chmodSync(place.file, 0); // And if nothing at all has changed, nobody opens it.
    if (!root) assert.deepEqual((await place.ask(NATIVE)).body, { ...first.body, reused: true });
    fs.chmodSync(place.file, 0o600);
    assert.equal(place.handoffs().length, 1);
    // The same words, but now something is missing: that is another file.
    fs.appendFileSync(place.file, '{"type": "user", "uu');
    const { body, handoff } = await place.ask(NATIVE);
    assert.deepEqual([body["reused"], handoff.coverage, body["fingerprint"]], [false, "partial", first.body["fingerprint"]]);
  });

  test("of one that goes on and on the last three files stay", async (t) => {
    const place = await withTalk(t, "Hello", "Hello yourself.");
    const other = place.put(claudePath(OTHER_ID), talk("Another one").text());
    const kept = await place.ask({ ...NATIVE, native_id: OTHER_ID });
    const bySid = await place.ask({ sid: "cli-1" });
    const paths: string[] = [];
    for (let n = 0; n < 6; n += 1) {
      fs.writeFileSync(place.file, talk("Hello", "Hello yourself.", `And ${n}?`).text());
      const { body } = await place.ask(NATIVE);
      paths.push(String(body["path"]));
      fs.utimesSync(String(body["path"]), 1000 + n, 1000 + n);
    }
    assert.deepEqual(paths.map((path) => fs.existsSync(path)), [false, false, false, true, true, true]);
    for (const { body } of [kept, bySid]) assert.ok(fs.existsSync(String(body["path"])));
    assert.ok(fs.existsSync(other));
  });

  test("but all that come from a log, because the next turn writes over it", async (t) => {
    const place = await installed(t, { "acp-1": { ...ENTRY, target: "acp:mock", kind: "acp" } }, { "acp-1.md": "" });
    for (let n = 0; n < 6; n += 1) {
      fs.writeFileSync(place.log("acp-1.md"), `answer ${"x".repeat(n)}\n`);
      assert.equal((await place.ask({ sid: "acp-1" })).body["reused"], false);
    }
    assert.equal(place.handoffs().length, 6);
  });

  test("a file that somebody has changed or damaged is written anew", async (t) => {
    const place = await withTalk(t, "My key is sk-1", "Fine.");
    const { body } = await place.ask(NATIVE);
    const path = String(body["path"]);
    const whole = fs.readFileSync(path, "utf8");
    for (const [name, change] of [
      ["other words", () => fs.writeFileSync(path, whole.replace("sk-1", "****"))],
      ["cut in its turns", () => fs.truncateSync(path, whole.indexOf('"Fine.'))],
      ["cut at its end", () => fs.truncateSync(path, whole.length - 3)],
      ["a link", () => (fs.renameSync(path, `${path}.x`), fs.symlinkSync(`${path}.x`, path))],
    ] as const) {
      change();
      const again = await place.ask(NATIVE);
      assert.deepEqual([again.body, fs.readFileSync(path, "utf8")], [body, whole], name);
      assert.ok(fs.lstatSync(path).isFile(), name);
      assert.equal((await place.ask(NATIVE)).body["reused"], true, name);
    }
  });

  test("a file and a folder that others can open are closed again", async (t) => {
    const place = await withTalk(t, "Hello", "Hello yourself.");
    const path = String((await place.ask(NATIVE)).body["path"]);
    fs.chmodSync(path, 0o644);
    fs.chmodSync(join(path, ".."), 0o755);
    assert.equal((await place.ask(NATIVE)).body["reused"], true);
    assert.equal(fs.statSync(path).mode & 0o777, 0o600);
    await Core.prepare({ folder: place.folder, home: place.home, keepDays: 0, say: place.say });
    assert.equal(fs.statSync(join(path, "..")).mode & 0o777, 0o700);
  });

  test("the log of a session, too, until something happens in it", async (t) => {
    const place = await installed(t, { "acp-1": { ...ENTRY, target: "acp:mock", kind: "acp" } }, { "acp-1.md": "one\n" });
    const ask = async (): Promise<unknown> => (await place.ask({ sid: "acp-1" })).body["reused"];
    assert.deepEqual([await ask(), await ask()], [false, true]);
    fs.appendFileSync(place.log("acp-1.md"), "two\n");
    assert.deepEqual([await ask(), await ask()], [false, true]);
  });
});

describe("a session of which paihuo has no more than its log", () => {
  test("gives its latest turn, and why it is not more", async (t) => {
    const long = "\u6d3e".repeat(80);
    const sessions = {
      "acp-1": { ...ENTRY, target: "acp:mock", kind: "acp", session: ID },
      "a2a-1": { ...ENTRY, target: "a2a:far", kind: "a2a", preview: long },
      "cli-1": cli("other", { session: ID }),
      "cli-2": cli("once"),
      "cli-3": cli("gone", { session: ID }),
      "cli-4": cli("claude", { session: ID }),
      "cli-5": cli("claude", { session: "../../../etc/passwd" }),
      "cli-6": cli("other", { session: "s", extract: "json-field:text", preview: "" }),
      "gemini-1": { ...ENTRY, target: "gemini:web", kind: "gemini", files: ["/a.png", 5] },
      "echo-1": { ...ENTRY, target: "echo:plain", kind: "acp" },
    };
    const logs = Object.fromEntries(Object.keys(sessions).map((sid) => [`${sid}.md`, "one\ntwo\n"]));
    const place = await installed(t, sessions, { ...logs, "cli-6.md": '{"x": 1}\n{"text": "said"}\n' });
    const why = "paihuo cannot read the conversations of this target yet";
    const none = "the target keeps no conversation that has an id";
    const unkept = "what the user has said is not kept once the turn is over";
    for (const [sid, reason, said = "one\ntwo\n"] of [
      ["acp-1", why],
      ["a2a-1", why],
      ["cli-1", why],
      ["cli-2", none],
      ["cli-3", "the target is not in cli-targets.json any more"],
      ["cli-4", "its own conversation is not there any more"],
      ["cli-5", none],
      ["cli-6", why, "said"],
      ["gemini-1", why],
      ["echo-1", why],
    ] as const) {
      const { status, handoff } = await place.ask({ sid });
      // What the entry has of the message, a turn of these kinds has written over with its output.
      const asked = sid === "gemini-1" ? ["user: Hello"] : [];
      const all = asked.length > 0 ? reason : `${reason}; ${unkept}`;
      assert.deepEqual([status, cover(handoff)], [200, ["latest-turn", `${LOG_ONLY}: ${all}`]], sid);
      assert.deepEqual(words(handoff), [...asked, `assistant: ${said}`], sid);
      assert.equal(handoff.source["path"], place.log(`${sid}.md`));
      assert.deepEqual(handoff.files, sid === "gemini-1" ? ["/a.png"] : []);
      assert.equal(handoff.source["kind"], sid.split("-")[0] === "echo" ? "acp" : sid.split("-")[0]);
    }
  });

  test("a log that is not whole, and none", async (t) => {
    const acp = { ...ENTRY, target: "gemini:web", kind: "gemini" };
    const why = "paihuo cannot read the conversations of this target yet";
    const logs = { "acp-1.md": "words\n[truncated at 2MB]\n" };
    const long = "\u6d3e".repeat(80);
    const others = { "acp-3": { ...acp, preview: "" }, "acp-4": { ...acp, preview: long } };
    const place = await installed(t, { "acp-1": acp, "acp-2": acp, ...others }, { ...logs, "acp-4.md": "words\n" });
    const { handoff } = await place.ask({ sid: "acp-4" });
    assert.deepEqual(words(handoff), [`user: ${long}`, "assistant: words\n"]);
    assert.match(handoff.reason ?? "", /; of what the user has said there are only the first 80 characters$/);
    const [cut, none] = [await place.ask({ sid: "acp-1" }), await place.ask({ sid: "acp-2" })];
    assert.deepEqual(cover(cut.handoff), ["latest-turn", `${LOG_ONLY}: ${why}; its log is not whole`]);
    assert.deepEqual([words(none.handoff), cover(none.handoff)], [["user: Hello"], ["latest-turn", `${LOG_ONLY}: ${why}; it has no output`]]);
    const nothing = await place.ask({ sid: "acp-3" });
    assert.deepEqual([nothing.status, nothing.handoff.turns, nothing.handoff.coverage], [200, [], "latest-turn"]);
  });

  test("a conversation that is there and cannot be read", { skip: root }, async (t) => {
    const place = await withTalk(t, "Hello", "Hello yourself.");
    fs.chmodSync(place.file, 0);
    const { handoff } = await place.ask({ sid: "cli-1" });
    assert.deepEqual(words(handoff), ["assistant: Hello yourself.\n"]);
    assert.equal(handoff.coverage, "latest-turn");
    const why = `its own conversation cannot be read: [Errno 13] Permission denied: '${place.file}'`;
    assert.equal(handoff.reason, `${LOG_ONLY}: ${why}; what the user has said is not kept once the turn is over`);
    fs.chmodSync(place.log("cli-1.md"), 0);
    fs.utimesSync(place.log("cli-1.md"), 5000, 5000);
    const log = `conversation cannot be read: [Errno 13] Permission denied: '${place.log("cli-1.md")}'`;
    assert.deepEqual(refused(await place.ask({ sid: "cli-1" })), [502, log]);
  });
});

describe("what is refused", () => {
  test("says why, with a status that fits", async (t) => {
    const old = { ...ENTRY, kind: "cli", target: "cli:claude" };
    const sessions = {
      "cli-aaaa-1": old, "cli-aaaa-2": old, "cli-removed": { ...old, removed: true },
      "box/cli-1": { ...old, node: "box", target: "box/cli:claude" },
    };
    const place = await installed(t, sessions);
    enable(place.folder, "echo");
    const [later, native] = ["are not in the TypeScript version of paihuo yet", { native_id: ID }];
    const only = "native_id works only for cli: targets that run Claude Code or Codex";
    for (const [fields, status, error] of [
      [{}, 400, "sid, or target and native_id, required"],
      [{ sid: null, target: null }, 400, "sid, or target and native_id, required"],
      [{ sid: "" }, 400, "sid, or target and native_id, required"],
      [{ sid: 5 }, 400, "sid must be a string"],
      [{ target: ["cli:claude"], ...native }, 400, "target must be a string"],
      [{ target: "cli:claude", native_id: { x: 1 } }, 400, "native_id must be a string"],
      [{ target: "cli:claude" }, 400, "native_id required"],
      [native, 400, "target required"],
      [{ sid: "cli-aaaa-1", ...native }, 400, "either sid, or target and native_id"],
      [{ sid: "cli-aaaa-1", target: "cli:claude" }, 400, "either sid, or target and native_id"],
      [{ sid: "cli-none" }, 404, "sid not found"],
      [{ sid: "cli-aaaa" }, 409, "ambiguous sid"],
      [{ sid: "cli-removed" }, 404, "sid not found"],
      [{ sid: "box/cli-1" }, 410, "node is gone"],
      [{ sid: "box/cli-2" }, 501, `conversations on other machines ${later}`],
      [{ sid: "of-the-island" }, 501, `conversations of Vibe Island ${later}`],
      [{ target: "cli:none", ...native }, 400, "unknown cli target"],
      [{ target: "cli:other", ...native }, 400, only],
      [{ target: "acp:mock", ...native }, 400, only],
      [{ target: "a2a:far", ...native }, 400, only],
      [{ target: "echo:one", ...native }, 400, only],
      [{ target: "gemini:web", ...native }, 501, `conversations of this target ${later}`],
      [{ target: "codex-1", ...native }, 501, `conversations of this target ${later}`],
      [{ target: "box/cli:claude", ...native }, 501, `conversations on other machines ${later}`],
      [NATIVE, 404, "conversation not found"],
      [{ target: "cli:codex", ...native }, 404, "conversation not found"],
    ] as const) {
      assert.deepEqual(refused(await place.ask(fields)), [status, error], JSON.stringify(fields));
    }
    assert.equal(fs.existsSync(join(place.folder, "handoffs")), false);
  });

  test("an id of a wrong form touches nothing", async (t) => {
    const place = await withTalk(t, "Hello", "Hello yourself.");
    place.put(".claude/projects/x.jsonl", talk("outside").text());
    for (const id of ["../x", "x", ".", "*", `${ID}/..`, `../-x-project/${ID}`, `${ID}\n`.repeat(2), `${ID}\0`, ID.replace("-", ""), "x".repeat(1e6)]) {
      for (const target of ["cli:claude", "cli:codex"]) {
        assert.deepEqual(refused(await place.ask({ target, native_id: id })), [400, "native_id must be a UUID"], id.slice(0, 50));
      }
    }
  });

  test("a file that is no conversation", { skip: root }, async (t) => {
    const place = await installed(t);
    const secret = place.put("secret.jsonl", talk("a secret").text());
    fs.mkdirSync(join(place.home, ".claude/projects/-x-project"), { recursive: true });
    const file = join(place.home, claudePath());
    const error = (why: string): readonly [number, string] => [502, `conversation cannot be read: ${why}`];
    fs.symlinkSync(secret, file);
    assert.deepEqual(refused(await place.ask(NATIVE)), error("its file is a link"));
    fs.rmSync(file);
    place.put(join("elsewhere", `${ID}.jsonl`), talk("a secret").text());
    fs.symlinkSync(join(place.home, "elsewhere"), join(place.home, ".claude/projects/-linked"));
    assert.deepEqual(refused(await place.ask(NATIVE)), [404, "conversation not found"]);
    fs.mkdirSync(join(place.home, ".claude/projects/-sealed"), { mode: 0 });
    const inside = join(place.home, ".claude/projects/-sealed", `${ID}.jsonl`);
    assert.deepEqual(refused(await place.ask(NATIVE)), error(`[Errno 13] Permission denied: '${inside}'`));
    fs.rmdirSync(join(place.home, ".claude/projects/-sealed"));
    fs.mkdirSync(file);
    assert.deepEqual(refused(await place.ask(NATIVE)), error("in the place of its file is something else"));
    fs.rmdirSync(file);
    fs.writeFileSync(file, "x\n", { mode: 0 });
    assert.deepEqual(refused(await place.ask(NATIVE)), error(`[Errno 13] Permission denied: '${file}'`));
    fs.chmodSync(file, 0o600);
    assert.deepEqual(refused(await place.ask(NATIVE)), error("there is no message in it; 1 line of its file cannot be read"));
    fs.writeFileSync(file, "");
    assert.deepEqual(refused(await place.ask(NATIVE)), error("there is no message in it"));
    fs.writeFileSync(file, Buffer.from('{"type": "user", "uuid": "1", "message": {"content": "\xff"}}\n', "latin1"));
    assert.deepEqual(refused(await place.ask(NATIVE)), error("there is no message in it; 1 line of its file cannot be read"));
    fs.chmodSync(join(place.home, ".claude/projects"), 0);
    assert.deepEqual(refused(await place.ask(NATIVE)), error(`[Errno 13] Permission denied: '${join(place.home, ".claude/projects")}'`));
  });

  test("a disk that takes no file is an error of ours, and leaves none behind", { skip: root }, async (t) => {
    const place = await withTalk(t, "Hello", "Hello yourself.");
    fs.mkdirSync(join(place.folder, "handoffs"));
    fs.writeFileSync(join(place.folder, "x"), "");
    fs.rmdirSync(join(place.folder, "handoffs"));
    fs.symlinkSync(join(place.folder, "x"), join(place.folder, "handoffs"));
    await assert.rejects(place.ask(NATIVE));
  });
});

describe("many at once", () => {
  test("a hundred who want the same get one file", async (t) => {
    const place = await withTalk(t, "Hello", "Hello yourself.");
    const all = await Promise.all(Array.from({ length: 100 }, () => place.ask(NATIVE)));
    assert.equal(new Set(all.map(({ body }) => body["path"])).size, 1);
    assert.equal(all.filter(({ body }) => body["reused"] === false).length, 1);
    assert.equal(place.handoffs().length, 1);
  });

  test("a hundred who want different ones get theirs, and others get their answers meanwhile", async (t) => {
    const place = await installed(t);
    const ids = Array.from({ length: 100 }, (_, n) => ID.replace(/^1111/, String(n).padStart(4, "0")));
    const filler = "words ".repeat(20_000);
    ids.forEach((id, n) => place.put(claudePath(id), talk(`number ${n}`, filler).text()));
    let isOver = false;
    const all = Promise.all(ids.map((id) => place.ask({ ...NATIVE, native_id: id }))).finally(() => (isOver = true));
    let others = 0;
    while (!isOver) {
      assert.equal((await place.core.sessions(me)).status, 200);
      others += 1;
      await new Promise((resolve) => setImmediate(resolve));
    }
    (await all).forEach(({ handoff }, n) => assert.equal(handoff.turns[0]?.text, `number ${n}`));
    assert.equal(place.handoffs().length, 100);
    assert.ok(others >= 100, String(others));
  });

  test("a conversation that goes on meanwhile is whole up to some line", async (t) => {
    const place = await installed(t);
    const one = new ClaudeCode();
    one.user("begin");
    const file = place.put(claudePath(), one.text());
    let isOver = false;
    const writing = (async () => {
      for (let n = 0; n < 200; n += 1) {
        const { length } = one.lines;
        one.says(`${n} ${"x".repeat(2000)}`);
        const text = `${JSON.stringify(one.lines[length])}\n`;
        const half = Math.floor(text.length / 2);
        fs.appendFileSync(file, text.slice(0, half));
        await new Promise((resolve) => setTimeout(resolve, 1));
        fs.appendFileSync(file, text.slice(half));
      }
      isOver = true;
    })();
    const seen: Given[] = [];
    while (!isOver) seen.push(await place.ask(NATIVE));
    await writing;
    seen.push(await place.ask(NATIVE));
    for (const { status, handoff } of seen) {
      assert.equal(status, 200);
      handoff.turns.slice(1).forEach(({ text }, n) => assert.equal(text.split(" ")[0], String(n)));
      const isKnown = handoff.coverage === "full" || handoff.reason === "its last line is still being written";
      assert.ok(isKnown, handoff.reason ?? "");
    }
    assert.deepEqual([seen.at(-1)?.handoff.turns.length, seen.at(-1)?.handoff.coverage], [201, "full"]);
  });
});

describe("a source that changes while it is read", () => {
  /** A conversation in which each line has as many bytes as in the other ones. */
  const version = (text: string, shift = ""): string => {
    const one = talk(text, "ok");
    const lines = one.lines.map((line) => JSON.stringify(line).replaceAll("-8000-", `-${text}000-`));
    return `${shift}${lines.join("\n")}\n`.padEnd(2000);
  };

  test("is read again", async (t) => {
    // Of a small file, the first look is one read and the second look another one.
    for (const next of [version("9"), version("9", "\n"), version("9").slice(0, 1500)]) {
      await t.test(`${next.length} ${next[0]}`, async (t) => {
        const place = await installed(t);
        const file = place.put(claudePath(), version("8"));
        await beforeRead(t, file, (number) => number === 2, () => fs.writeFileSync(file, next));
        const { status, handoff } = await place.ask(NATIVE);
        assert.deepEqual([status, words(handoff), cover(handoff)], [200, ["user: 9", "assistant: ok"], FULL]);
      });
    }
  });

  test("but not for ever", async (t) => {
    const place = await installed(t);
    const file = place.put(claudePath(), version("0"));
    let count = 0;
    await beforeRead(t, file, () => true, () => fs.writeFileSync(file, version(String((count += 1) % 10))));
    assert.deepEqual(refused(await place.ask(NATIVE)), [502, "conversation cannot be read: it was changed while it was read"]);
    assert.equal(count, 6);
  });
});

test("of a file with more than 200 MB the end counts", async (t) => {
  const place = await installed(t);
  const one = talk("Hello", "Hello yourself.", "And now?", "Nothing.");
  const lines = one.lines.map((line) => `${JSON.stringify(line)}\n`);
  const file = place.put(claudePath(), lines.slice(0, 2).join(""));
  fs.truncateSync(file, 200_000_000); // A hole, which takes no place on the disk.
  fs.appendFileSync(file, `\n${lines.slice(2).join("")}`);
  const { handoff } = await place.ask(NATIVE);
  assert.deepEqual(words(handoff), ["user: And now?", "assistant: Nothing."]);
  assert.deepEqual(cover(handoff), ["partial", "only the last 200 MB of its file were read"]);
});

describe("the latest turn", () => {
  test("is another one if it still runs, or if somebody has asked something else", async (t) => {
    const place = await installed(t, {}, { "acp-1.md": "one\n" });
    const { folder, clock, say } = place;
    const sources = { logs: new Logs(folder), targets: new Targets(folder, folder, say), plugins: new Plugins(folder, folder, say) };
    const parts = { ...sources, handoffs: new Handoffs(folder), clock };
    const transcripts = new Transcripts({ ...parts, programs: { claude: folder, codex: folder } });
    const entry = (preview: string) => entryOf({ ...ENTRY, target: "gemini:web", kind: "gemini", preview });
    const why = `${LOG_ONLY}: paihuo cannot read the conversations of this target yet`;
    const seen = [];
    for (const [preview, isRunning] of [["a", true], ["a", false], ["b", false], ["b", false]] as const) {
      const { body } = await transcripts.ofSession("acp-1", entry(preview), isRunning);
      seen.push([body["reason"], body["reused"]]);
    }
    assert.deepEqual(seen, [[`${why}; the turn still runs`, false], [why, false], [why, false], [why, true]]);
  });

  test("of a very long log is its end", async (t) => {
    const acp = { ...ENTRY, target: "gemini:web", kind: "gemini" };
    const place = await installed(t, { "acp-1": acp, "acp-2": acp });
    fs.writeFileSync(place.log("acp-1.md"), `begin\n${"\u0001".repeat(9_000_000)}end`); // Each is six in JSON.
    fs.writeFileSync(place.log("acp-2.md"), `begin\n{"x": "${" ".repeat(33_000_000)}"}\nend`);
    for (const sid of ["acp-1", "acp-2"]) {
      const { body, handoff } = await place.ask({ sid });
      assert.match(handoff.reason ?? "", /; its log is not whole$/);
      assert.deepEqual([handoff.turns.length, handoff.turns[1]?.text.slice(-3)], [2, "end"]);
      assert.ok(Number(body["bytes"]) <= 50_000_000);
    }
  });
});

test("what a crash has left half written is gone after the next start", async (t) => {
  const place = await withTalk(t, "Hello", "Hello yourself.");
  const { body } = await place.ask(NATIVE);
  fs.writeFileSync(`${String(body["path"])}.tmp`, "half");
  await Core.prepare({ folder: place.folder, home: place.home, keepDays: 0, say: place.say });
  assert.deepEqual(place.handoffs(), [`${String(body["id"])}.raw.json`]);
});

test("a file has at most 50 MB, and what is oldest goes first", async (t) => {
  const place = await installed(t);
  const one = talk("Read all of it");
  for (let n = 0; n < 60; n += 1) {
    one.assistant(`m${n}`, [{ type: "tool_use", id: `t${n}`, name: "Read", input: { n } }]);
    one.user([{ type: "tool_result", tool_use_id: `t${n}`, content: String(n % 10).repeat(1_000_000) }]);
  }
  one.says("That was a lot.");
  place.put(claudePath(), one.text());
  const { body, handoff } = await place.ask(NATIVE);
  assert.ok(Number(body["bytes"]) > 48_000_000 && Number(body["bytes"]) <= 50_000_000, String(body["bytes"]));
  assert.deepEqual(words(handoff), ["user: Read all of it", "assistant: That was a lot."]);
  assert.match(handoff.reason ?? "", /^the oldest \d+ thoughts, tool calls and results are left out, because a file has at most 50 MB$/);
});

test("a large conversation does not stop the others, and is as whole as a small one", async (t) => {
  const place = await installed(t);
  const one = new ClaudeCode();
  one.user("Read all of it");
  const output = 'a line of "code" \u6d3e\n'.repeat(2000);
  for (let n = 0; n < 900; n += 1) {
    one.assistant(`m${n}`, [{ type: "tool_use", id: `t${n}`, name: "Read", input: { n } }]);
    one.user([{ type: "tool_result", tool_use_id: `t${n}`, content: `${n} ${output}` }], { toolUseResult: { file: output } });
    if (n % 100 === 99) one.says(`${n + 1} files`);
  }
  const file = place.put(claudePath(), one.text());
  assert.ok(fs.statSync(file).size > 70_000_000);
  let isOver = false;
  const asked = place.ask(NATIVE).finally(() => (isOver = true));
  let others = 0;
  while (!isOver) {
    await place.core.sessions(me);
    others += 1;
    await new Promise((resolve) => setTimeout(resolve, 1));
  }
  const { handoff } = await asked;
  assert.deepEqual([handoff.turns.length, cover(handoff)], [10, FULL]);
  assert.equal(handoff.turns[9]?.text, "900 files");
  assert.ok(others > 20, String(others));
});
