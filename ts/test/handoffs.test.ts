import assert from "node:assert/strict";
import * as fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { Handoffs, handoffId } from "../src/core/handoffs.ts";
import type { Head } from "../src/core/handoffs.ts";
import { folder, python } from "./help.ts";
import { beforeRead } from "./transcript-help.ts";

const SOURCE = { target: "cli:claude", kind: "cli", sid: null, native_id: "x", url: null, node: null, path: "/x" };
const TURNS = ['{"role":"user","text":"\u6d3e \u2028\\u0001\\n\u{1f600}"}', '{"role":"assistant","text":""}'];

function head(id: string, more: Partial<Head> = {}): Head {
  return { id, source: SOURCE, coverage: "full", reason: null, extracted_at: "2026-12-24T01:02:03Z", ...more };
}

function place(t: TestContext): { readonly dir: string; readonly handoffs: Handoffs } {
  const root = folder(t);
  return { dir: join(root, "handoffs"), handoffs: new Handoffs(root) };
}

describe("a file with a conversation", () => {
  test("is private, whole JSON, and has one turn on each line", async (t) => {
    const { dir, handoffs } = place(t);
    const id = handoffId(null, ["a"], []);
    const old = process.umask(0);
    const written = await handoffs.keep(head(id), TURNS, ["/a b"]);
    process.umask(old);
    const path = join(dir, `${id}.raw.json`);
    assert.equal(written.path, path);
    assert.deepEqual([fs.statSync(dir).mode & 0o777, fs.statSync(path).mode & 0o777], [0o700, 0o600]);
    const text = fs.readFileSync(path, "utf8");
    assert.equal(written.bytes, Buffer.byteLength(text));
    const { turns, files, ...rest } = JSON.parse(text) as { turns: object[]; files: string[] };
    assert.deepEqual(rest, { ...head(id), fingerprint: written.fingerprint, turn_count: 2 });
    assert.deepEqual([turns, files], [TURNS.map((line) => JSON.parse(line) as object), ["/a b"]]);
    assert.ok(text.includes(`\n    ${TURNS[0]},\n    ${TURNS[1]}\n`));
    assert.deepEqual(await handoffs.find(id), written);
  });

  test("has a fingerprint that anybody can work out", async (t) => {
    const { handoffs } = place(t);
    const { path, fingerprint } = await handoffs.keep(head(handoffId(null, [], [])), TURNS, []);
    const script = `
import hashlib, json, sys
turns = json.load(open(sys.argv[1], encoding="utf-8"))["turns"]
text = json.dumps(turns, ensure_ascii=False, separators=(",", ":"))
print(hashlib.sha256(text.encode("utf-8")).hexdigest(), end="")`;
    assert.equal(python(script, path), fingerprint);
    const again = await handoffs.keep(head(handoffId(null, ["other"], []), { reason: "x" }), TURNS, []);
    assert.equal(again.fingerprint, fingerprint);
    const none = await handoffs.keep(head(handoffId(null, ["none"], [])), [], []);
    assert.deepEqual([python(script, none.path), none.turn_count], [none.fingerprint, 0]);
  });

  test("is not found if it is not one of ours", async (t) => {
    const { dir, handoffs } = place(t);
    const id = handoffId("cli-1", ["a"], []);
    assert.equal(await handoffs.find(id), null);
    const { path } = await handoffs.keep(head(id), TURNS, []);
    const text = fs.readFileSync(path, "utf8");
    for (const other of ["", "{}", "x", text.replace(id, "ho_x"), text.replace('"turn_count": 2', '"turn_count": "2"'), text.replace('"turn_count": 2', '"turn_count": 3'), text.slice(0, 100), "x\n".repeat(600_000)]) {
      fs.writeFileSync(path, other);
      assert.equal(await handoffs.find(id), null, other.slice(0, 200));
    }
    fs.rmSync(path);
    fs.mkdirSync(path);
    await assert.rejects(handoffs.find(id));
    assert.deepEqual(fs.readdirSync(dir), [`${id}.raw.json`]);
  });

  test("one that is deleted just when it is found is not there", async (t) => {
    const { handoffs } = place(t);
    const id = handoffId(null, ["a"], []);
    const { path } = await handoffs.keep(head(id), TURNS, []);
    const real = fs.promises.utimes;
    const utimes = t.mock.method(fs.promises, "utimes", ((name: string, ...times: [number, number]) => {
      if (name === path) fs.rmSync(path, { force: true }); // By a clean-up.
      return real(name, ...times);
    }) as typeof fs.promises.utimes);
    syncBuiltinESMExports();
    t.after(() => {
      utimes.mock.restore();
      syncBuiltinESMExports();
    });
    assert.equal(await handoffs.find(id, 5000), null);
  });

  test("of an earlier state counts if it says the same", async (t) => {
    const { dir, handoffs } = place(t);
    const id = (state: string, which = "x"): string => handoffId("cli-1", [which], [state]);
    const first = await handoffs.keep(head(id("1")), TURNS, ["/a"]);
    fs.utimesSync(first.path, 1000, 1000);
    assert.deepEqual(await handoffs.keep(head(id("2")), TURNS, ["/a"], 5_000_000), first);
    assert.equal(fs.statSync(first.path).mtimeMs, 5_000_000); // It is as good as new.
    const others = [
      await handoffs.keep(head(id("3")), TURNS, ["/b"]),
      await handoffs.keep(head(id("4"), { coverage: "partial", reason: "x" }), TURNS, ["/a"]),
      await handoffs.keep(head(id("1", "y")), TURNS, ["/a"]),
      await handoffs.keep(head(handoffId("cli-2", ["x"], ["1"])), TURNS, ["/a"]),
    ];
    assert.equal(new Set([first, ...others].map(({ path }) => path)).size, 5);
    fs.writeFileSync(join(dir, "notes.txt"), "mine");
    await handoffs.keep(head(id("5")), [], []); // The fourth one of this conversation.
    assert.deepEqual([first, ...others].map(({ path }) => fs.existsSync(path)), [false, true, true, true, true]);
    assert.ok(fs.existsSync(join(dir, "notes.txt")));
  });

  test("that is cut while it is looked at does not count", async (t) => {
    const { handoffs } = place(t);
    const id = handoffId(null, ["a"], []);
    const { path } = await handoffs.keep(head(id), Array.from({ length: 5 }, () => `{"text":"${"x".repeat(200_000)}"}`), []);
    await beforeRead(t, path, (number) => number === 2, () => fs.truncateSync(path, 1000));
    assert.equal(await handoffs.find(id), null);
  });

  test("its name tells the session, if that can be a name", () => {
    assert.match(handoffId("cli-0a-1", ["x"], []), /^ho_cli-0a-1_[0-9a-f]{32}$/);
    for (const sid of [null, "cli-../x", "cli-A", "x", `cli-${"1".repeat(200)}`]) {
      assert.match(handoffId(sid, ["x"], []), /^ho_[0-9a-f]{32}$/);
    }
    assert.notEqual(handoffId(null, ["a", "b"], []), handoffId(null, ["ab"], []));
    const [one, other] = [handoffId("cli-1", ["x"], ["1"]), handoffId("cli-1", ["x"], ["2"])];
    assert.ok(one !== other && one.slice(0, -16) === other.slice(0, -16));
    assert.notEqual(handoffId(null, ["a", null], []), handoffId(null, ["a", "null"], []));
  });
});

describe("the clean-up", () => {
  const DAY = 86_400;
  const NOW = 1_800_000_000;

  /** Files of so many days: [the session, the days]. */
  async function filled(t: TestContext, files: readonly (readonly [string | null, number])[]) {
    const { dir, handoffs } = place(t);
    const paths: string[] = [];
    for (const [sid, days] of files) {
      const { path } = await handoffs.keep(head(handoffId(sid, [String(paths.length)], [])), [], []);
      fs.utimesSync(path, NOW - days * DAY, NOW - days * DAY);
      paths.push(path);
    }
    const left = (): number[] => paths.flatMap((path, index) => (fs.existsSync(path) ? [index] : []));
    return { dir, handoffs, left };
  }

  test("takes those of its sessions, and old ones without a session", async (t) => {
    const { dir, handoffs, left } = await filled(t, [["cli-gone", 0], ["cli-there", 9], ["cli-lost", 9], ["cli-lost", 1], [null, 9], [null, 1]]);
    fs.writeFileSync(join(dir, "notes.txt"), "mine");
    fs.writeFileSync(join(dir, `${handoffId(null, ["half"], [])}.raw.json.tmp`), "half");
    fs.utimesSync(join(dir, "notes.txt"), 0, 0);
    const known = new Set(["cli-there"]);
    const problems = await handoffs.cleanUp(NOW - 3 * DAY, new Set(["cli-gone"]), (sid) => known.has(sid));
    assert.deepEqual([problems, left()], [[], [1, 3, 5]]);
    assert.ok(fs.existsSync(join(dir, "notes.txt")));
  });

  test("goes on if one cannot be deleted, and there may be nothing", async (t) => {
    const nothing = place(t);
    assert.deepEqual(await nothing.handoffs.cleanUp(NOW, new Set(), () => false), []);
    assert.equal(fs.existsSync(nothing.dir), false);
    const { dir, handoffs, left } = await filled(t, [[null, 9]]);
    const stuck = `${handoffId(null, ["stuck"], [])}.raw.json`;
    fs.mkdirSync(join(dir, stuck));
    fs.utimesSync(join(dir, stuck), 0, 0);
    const problems = await handoffs.cleanUp(NOW - 3 * DAY, new Set(), () => false);
    assert.equal(problems.length, 1);
    assert.match(problems[0] ?? "", /^cannot remove an old conversation: \[Errno \d+\] .*stuck|^cannot remove an old conversation: /);
    assert.deepEqual(left(), []);
  });

  test("what a crash has left half written goes at the next start", async (t) => {
    const { dir, handoffs, left } = await filled(t, [[null, 0]]);
    await new Handoffs(join(dir, "nowhere")).prepare();
    fs.writeFileSync(join(dir, `${handoffId("cli-1", ["x"], [])}.raw.json.tmp`), "half");
    fs.writeFileSync(join(dir, "mine.tmp"), "x");
    await handoffs.prepare();
    assert.deepEqual([left(), fs.readdirSync(dir).filter((name) => name.endsWith(".tmp"))], [[0], ["mine.tmp"]]);
  });

  test("one that is given again is as good as new", async (t) => {
    const { handoffs, left } = await filled(t, [[null, 9]]);
    await handoffs.find(handoffId(null, ["0"], []), NOW * 1000);
    await handoffs.cleanUp(NOW - 3 * DAY, new Set(), () => false);
    assert.deepEqual(left(), [0]);
  });
});
