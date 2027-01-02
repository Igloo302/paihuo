import assert from "node:assert/strict";
import * as fs from "node:fs";
import { syncBuiltinESMExports } from "node:module";
import { join } from "node:path";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { removeFile, removeFolder } from "../src/os/remove.ts";
import { folder, python } from "./help.ts";

const root = process.getuid?.() === 0;

describe("deleting", () => {
  test("a file, also one that is gone", async (t) => {
    const path = join(folder(t), "x");
    fs.writeFileSync(path, "x");
    await removeFile(path);
    await removeFile(path);
    assert.equal(fs.existsSync(path), false);
    await assert.rejects(removeFile(join(path, "..")));
  });

  test("a folder that takes away its own rights", { skip: root }, async (t) => {
    const path = join(folder(t), "files");
    fs.mkdirSync(join(path, "a", "b"), { recursive: true });
    fs.writeFileSync(join(path, "a", "b", "x"), "x");
    for (const part of [["a", "b"], ["a"], []]) fs.chmodSync(join(path, ...part), 0o000);
    await removeFolder(path);
    assert.equal(fs.existsSync(path), false);
    await removeFolder(path);
  });

  test("read-only folders beside many others", { skip: root }, async (t) => {
    const path = join(folder(t), "files");
    for (let round = 0; round < 5; round += 1) {
      for (let n = 0; n < 40; n += 1) {
        const inner = join(path, `${n}`, "inner");
        fs.mkdirSync(inner, { recursive: true });
        for (const place of [path, join(inner, ".."), inner]) fs.writeFileSync(join(place, `file ${n}`), "x");
        if (n % 10 === 0) for (const place of [inner, join(inner, "..")]) fs.chmodSync(place, 0o500);
      }
      await removeFolder(path);
      assert.equal(fs.existsSync(path), false);
    }
  });

  /** Runs `change` once, right before or after the folder number `count` is read. */
  function atReading(t: TestContext, when: "before" | "after", count: number, change: () => void): void {
    const real = fs.promises.readdir as (...args: unknown[]) => Promise<unknown>;
    let seen = 0;
    const readdir = t.mock.method(fs.promises, "readdir", (async (...args: unknown[]) => {
      seen += 1;
      const now = seen === count;
      if (now && when === "before") change();
      const found = await real(...args);
      if (now && when === "after") change();
      return found;
    }) as typeof fs.promises.readdir);
    syncBuiltinESMExports();
    t.after(() => {
      readdir.mock.restore();
      syncBuiltinESMExports();
    });
  }

  for (const [name, when, count, left] of [
    ["before it is opened", "after", 1, ["x"]],
    ["when it is open", "before", 2, []],
  ] as const) {
    test(`a link that takes the place of a folder leads nowhere, ${name}`, async (t) => {
      const place = folder(t);
      const [path, other, aside] = [join(place, "files"), join(place, "other"), join(place, "aside")];
      fs.mkdirSync(join(path, "a"), { recursive: true });
      fs.writeFileSync(join(path, "a", "x"), "old");
      fs.mkdirSync(other);
      fs.writeFileSync(join(other, "x"), "keep");
      // Something that the agent has left behind still works there.
      atReading(t, when, count, () => {
        fs.renameSync(join(path, "a"), aside);
        fs.symlinkSync(other, join(path, "a"));
      });
      await assert.rejects(removeFolder(path)); // It can be tried again.
      assert.deepEqual([fs.readFileSync(join(other, "x"), "utf8"), fs.readdirSync(aside)], ["keep", left]);
      await removeFolder(path);
      assert.deepEqual([fs.existsSync(path), fs.readdirSync(other)], [false, ["x"]]);
    });
  }

  test("somebody else deletes it at the same time", async (t) => {
    const path = join(folder(t), "files");
    for (const part of ["a", "b", "c"]) fs.mkdirSync(join(path, part, "x"), { recursive: true });
    atReading(t, "before", 2, () => fs.rmSync(path, { recursive: true }));
    await removeFolder(path);
    fs.mkdirSync(join(path, "a"), { recursive: true });
    await Promise.all([removeFolder(path), removeFolder(path)]);
    assert.equal(fs.existsSync(path), false);
  });

  test("a folder that is deeper than a path can be long", async (t) => {
    const place = folder(t);
    const deep = `
import os, sys
os.chdir(sys.argv[1])
for _ in range(60):
    os.mkdir("x" * 100)
    os.chdir("x" * 100)
open("file", "w").close()`;
    python(deep, place);
    const removed = removeFolder(join(place, "x".repeat(100)));
    // A Mac makes a long path of the way into a folder again.
    if (process.platform === "darwin") return assert.rejects(removed, { code: "ENAMETOOLONG" });
    await removed;
    assert.deepEqual(fs.readdirSync(place), []);
  });

  test("a name that is no UTF-8", async (t) => {
    const path = join(folder(t), "files");
    fs.mkdirSync(path);
    const name = Buffer.concat([Buffer.from(`${path}/`), Buffer.from([0xc5, 0xc9, 0xbb, 0xee])]);
    try {
      fs.mkdirSync(name);
    } catch {
      return t.skip("this disk takes only UTF-8");
    }
    fs.writeFileSync(Buffer.concat([name, Buffer.from("/x")]), "x");
    await removeFolder(path);
    assert.equal(fs.existsSync(path), false);
  });

  test("a trailing slash on a link to a folder does not touch what is behind it", async (t) => {
    const place = folder(t);
    const other = join(place, "other");
    const link = join(place, "link");
    fs.mkdirSync(other);
    fs.writeFileSync(join(other, "x"), "keep");
    fs.symlinkSync(other, link);
    await removeFolder(`${link}/`);
    assert.deepEqual(fs.readdirSync(other), ["x"]);
    assert.equal(fs.lstatSync(link).isSymbolicLink(), true);
  });

  test("a trailing slash on a real folder still deletes it", async (t) => {
    const path = join(folder(t), "files");
    fs.mkdirSync(join(path, "a"), { recursive: true });
    fs.writeFileSync(join(path, "a", "x"), "x");
    await removeFolder(`${path}/`);
    assert.equal(fs.existsSync(path), false);
  });

  test("what is behind a link stays", async (t) => {
    const place = folder(t);
    const other = join(place, "other");
    fs.mkdirSync(other);
    fs.writeFileSync(join(other, "x"), "keep");
    fs.mkdirSync(join(place, "files", "cli-1"), { recursive: true });
    fs.symlinkSync(other, join(place, "files", "cli-1", "link"));
    await removeFolder(join(place, "files", "cli-1"));
    assert.equal(fs.existsSync(join(place, "files", "cli-1")), false);
    // The user keeps these elsewhere: neither the link itself nor a folder in one is touched.
    fs.symlinkSync(other, join(place, "files", "cli-2"));
    await removeFolder(join(place, "files", "cli-2"));
    fs.mkdirSync(join(other, "cli-3"));
    fs.symlinkSync(other, join(place, "images"));
    await removeFolder(join(place, "images", "cli-3"));
    assert.deepEqual(fs.readdirSync(other).sort(), ["cli-3", "x"]);
    assert.equal(fs.lstatSync(join(place, "files", "cli-2")).isSymbolicLink(), true);
  });

  test("an error reaches the caller", { skip: root }, async (t) => {
    const place = folder(t);
    fs.mkdirSync(join(place, "closed", "x"), { recursive: true });
    fs.chmodSync(join(place, "closed"), 0o500);
    await assert.rejects(removeFolder(join(place, "closed", "x")), { code: "EACCES" });
  });
});
