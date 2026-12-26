import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import * as fs from "node:fs";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { NotAFileError } from "../src/os/files.ts";
import { LinesFile, ShrunkError, stampOf } from "../src/os/lines.ts";
import { folder } from "./help.ts";

type Read = readonly [number, string | null, boolean];

/** The lines of a file with this content: [where it begins, its text, whether it has an end]. */
async function linesOf(t: TestContext, content: string | Buffer, start?: number, end?: number, most?: number): Promise<Read[]> {
  const path = join(folder(t), "x");
  fs.writeFileSync(path, content);
  const file = await LinesFile.open(path);
  const found: Read[] = [];
  for await (const { at, bytes, isWhole } of file.lines(start, end, most)) found.push([at, bytes?.toString() ?? null, isWhole]);
  await file.close();
  return found;
}

describe("the lines of a file", () => {
  test("come one by one, with their places", async (t) => {
    assert.deepEqual(await linesOf(t, ""), []);
    assert.deepEqual(await linesOf(t, "\n"), [[0, "", true]]);
    assert.deepEqual(await linesOf(t, "a\n\nb\r\n\u6d3e"), [[0, "a", true], [2, "", true], [3, "b\r", true], [6, "\u6d3e", false]]);
  });

  test("are whole wherever the pieces are cut that they are read in", async (t) => {
    const lines = Array.from({ length: 300 }, (_, n) => "\u6d3e".repeat((n * 7919) % 5000) + n);
    const found = await linesOf(t, lines.map((line) => `${line}\n`).join(""));
    assert.deepEqual(found.map(([, text]) => text), lines);
    let at = 0;
    for (const [index, [place]] of found.entries()) {
      assert.equal(place, at);
      at += Buffer.byteLength(lines[index] ?? "") + 1;
    }
  });

  test("a part of them begins with a whole one, and may end in the middle", async (t) => {
    const text = "one\ntwo\nthree\n";
    assert.deepEqual(await linesOf(t, text, 4), [[4, "two", true], [8, "three", true]]);
    assert.deepEqual(await linesOf(t, text, 5), [[8, "three", true]]);
    assert.deepEqual(await linesOf(t, text, 3), [[4, "two", true], [8, "three", true]]);
    assert.deepEqual(await linesOf(t, text, 0, 8), [[0, "one", true], [4, "two", true]]);
    assert.deepEqual(await linesOf(t, text, 4, 6), [[4, "tw", false]]);
    assert.deepEqual(await linesOf(t, text, 14), []);
    assert.deepEqual(await linesOf(t, text, 9), []);
  });

  test("one that is too long is named, and takes no memory", async (t) => {
    const found = await linesOf(t, `a\n${"x".repeat(1_000_001)}\n${"y".repeat(1_000_000)}\n${"z".repeat(3_000_000)}`, 0, undefined, 1_000_000);
    const short = found.map(([at, text, isWhole]) => [at, text?.length ?? null, isWhole]);
    assert.deepEqual(short, [[0, 1, true], [2, null, true], [1_000_004, 1_000_000, true], [2_000_005, null, false]]);
  });
});

test("what is written meanwhile does not count, and what is taken away is an error", async (t) => {
  const path = join(folder(t), "x");
  fs.writeFileSync(path, "one\ntwo\n");
  const file = await LinesFile.open(path);
  t.after(() => file.close());
  fs.appendFileSync(path, "three\n");
  const count = async (): Promise<number> => {
    let found = 0;
    for await (const _ of file.lines()) found += 1;
    return found;
  };
  assert.deepEqual([file.size, await count()], [8, 2]);
  fs.truncateSync(path, 4);
  await assert.rejects(count(), ShrunkError);
});

describe("what is no file of the user", () => {
  test("a link, a folder and a pipe are not read", async (t) => {
    const place = folder(t);
    fs.writeFileSync(join(place, "file"), "x");
    fs.symlinkSync(join(place, "file"), join(place, "link"));
    fs.mkdirSync(join(place, "folder"));
    spawnSync("mkfifo", [join(place, "pipe")]);
    await assert.rejects(LinesFile.open(join(place, "link")), { code: "ELOOP" });
    for (const name of ["folder", "pipe"]) await assert.rejects(LinesFile.open(join(place, name)), NotAFileError);
    await assert.rejects(LinesFile.open(join(place, "none")), { code: "ENOENT" });
  });

  test("the stamp of a file changes with its size and its time", async (t) => {
    const path = join(folder(t), "x");
    assert.equal(await stampOf(path), null);
    fs.writeFileSync(path, "one");
    fs.utimesSync(path, 1000, 1000.5);
    const first = await stampOf(path);
    assert.equal(first, "3 1000500000000");
    fs.utimesSync(path, 1000, 1000.501);
    assert.notEqual(await stampOf(path), first);
    fs.writeFileSync(path, "three");
    fs.utimesSync(path, 1000, 1000.5);
    assert.equal(await stampOf(path), "5 1000500000000");
  });
});
