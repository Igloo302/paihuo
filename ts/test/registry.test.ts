import assert from "node:assert/strict";
import * as fs from "node:fs";
import { basename, join } from "node:path";
import { describe, test } from "node:test";

import { readRegistry, registryText } from "../src/core/registry.ts";
import { parseJson, writeJson } from "../src/os/json.ts";
import { coreVectors, installation } from "./core-help.ts";
import { vectors } from "./help.ts";

const root = process.getuid?.() === 0;
const EMPTY = '{\n  "runs": {},\n  "sessions": {}\n}\n';

describe("the format of registry.json", () => {
  test("is that of Python, byte for byte", async (t) => {
    const files = [...vectors.registries.map(({ file }) => file), ...coreVectors.folders.map(({ after }) => after)];
    for (const file of files) {
      const { registry, clock, say, said } = installation(t, file);
      const text = registryText(await readRegistry(registry, clock, say));
      assert.equal(text, file);
      assert.equal(text, `${writeJson(parseJson(file), 2)}\n`);
      assert.deepEqual(said, []);
    }
  });

  test("a file of Python that was never written, or has other things in it", async (t) => {
    for (const text of [null, "", " \n\t", "{}", '{"runs": null, "sessions": null}', '{"later": {"x": 1}, "sessions": {}}']) {
      const { registry, clock, say, said, folder } = installation(t, text);
      assert.equal(registryText(await readRegistry(registry, clock, say)), EMPTY);
      assert.deepEqual(said, []);
      assert.deepEqual(fs.readdirSync(folder).sort(), text === null ? ["logs"] : ["logs", "registry.json"]);
    }
  });

  test("entries that are no objects stay, and a number that only Python knows does no harm", async (t) => {
    const sessions = '{"a": "text", "b": null, "c": [1], "d": {"x": NaN}, "": {}, "__proto__": {"y": 1.0}, "7": {}}';
    const { registry, clock, say } = installation(t, `{"runs": {"r": 5}, "sessions": ${sessions}}`);
    const read = await readRegistry(registry, clock, say);
    assert.deepEqual([...read.sessions.keys()], ["a", "b", "c", "d", "", "__proto__", "7"]);
    const expected = `{"runs": {"r": 5}, "sessions": ${sessions.replace("NaN", "null")}}`;
    assert.equal(writeJson(parseJson(registryText(read))), expected);
  });
});

describe("a file that cannot be read", () => {
  const BAD = ['{"runs": {}, "sess', "\0\0\0\0", "[]", "5", '{"runs": 5, "sessions": []}', "\ufeff{}", '{"a": 1} x'];

  test("is moved aside as it is and named, and never written over", async (t) => {
    for (const [n, text] of [...BAD, Buffer.from([0x7b, 0xff, 0x7d])].entries()) {
      const { registry, clock, say, said, folder } = installation(t, null);
      fs.writeFileSync(registry, text);
      fs.chmodSync(registry, 0o644); // An editor may have made a new one.
      assert.equal(registryText(await readRegistry(registry, clock, say)), EMPTY);
      const aside = "registry.json.unreadable-20261224T120405Z";
      assert.equal(fs.statSync(join(folder, aside)).mode & 0o777, 0o600);
      assert.deepEqual(fs.readdirSync(folder).sort(), ["logs", aside], String(n));
      assert.deepEqual(fs.readFileSync(join(folder, aside)), Buffer.from(text));
      assert.equal(said.length, 1);
      assert.match(said[0] ?? "", new RegExp(`^registry\\.json cannot be read \\(.+\\): it is now ${aside}, and `));
      // It is read only at the start, and written over later.
      assert.match(said[0] ?? "", /; stop paihuo before you put it back$/);
    }
  });

  test("runs of another type take no session with them", async (t) => {
    for (const runs of ["[]", "5", '"x"', "true"]) {
      const before = `{"runs": ${runs}, "sessions": {"a": {"x": 1}}}`;
      const { registry, clock, say, said, folder } = installation(t, before);
      fs.chmodSync(registry, 0o644);
      const read = await readRegistry(registry, clock, say);
      assert.deepEqual([[...read.runs], [...read.sessions.keys()]], [[], ["a"]]);
      // The next write leaves the runs out, and somebody may be able to repair them.
      const aside = "registry.json.unreadable-20261224T120405Z";
      for (const path of [registry, join(folder, aside)]) assert.equal(fs.readFileSync(path, "utf8"), before);
      assert.equal(fs.statSync(join(folder, aside)).mode & 0o777, 0o600);
      assert.equal(said.length, 1);
      assert.match(said[0] ?? "", new RegExp(`^registry\\.json: "runs" is not an object; a copy of the file is ${aside}, and `));
    }
  });

  test("a link to a file that is not there is no empty folder", async (t) => {
    const { registry, clock, say, said, folder } = installation(t, null);
    const target = join(folder, "disk/registry.json"); // Such as one on a disk that is not mounted.
    fs.symlinkSync(target, registry);
    const error = { name: "StartError", message: "registry.json is a link to a file that is not there" };
    await assert.rejects(readRegistry(registry, clock, say), error);
    assert.deepEqual([fs.readlinkSync(registry), fs.readdirSync(folder).sort(), said], [target, ["logs", "registry.json"], []]);
    fs.mkdirSync(join(folder, "disk"));
    fs.writeFileSync(target, '{"sessions": {"a": {}}}');
    assert.deepEqual([...(await readRegistry(registry, clock, say)).sessions.keys()], ["a"]);
  });

  test("a second one in the same second gets a name of its own", async (t) => {
    const { registry, clock, say, folder } = installation(t, "first");
    await readRegistry(registry, clock, say);
    for (const text of ["second", "third"]) {
      fs.writeFileSync(registry, text);
      await readRegistry(registry, clock, say);
    }
    const left = fs.readdirSync(folder).filter((name) => name !== "logs").sort();
    assert.deepEqual(left.map((name) => fs.readFileSync(join(folder, name), "utf8")), ["first", "second", "third"]);
    assert.ok(left.every((name) => name.startsWith(`${basename(registry)}.unreadable-`)));
  });

  test("nothing of it is said, for it may hold anything", async (t) => {
    const { registry, clock, say, said } = installation(t, '{"runs": secret-token}');
    await readRegistry(registry, clock, say);
    assert.doesNotMatch(said.join(""), /secret/);
  });

  test("an error of the system is no broken file: nothing is moved, and paihuo does not start", { skip: root }, async (t) => {
    const { registry, clock, say, said, folder } = installation(t, "{}");
    fs.chmodSync(registry, 0o000);
    await assert.rejects(readRegistry(registry, clock, say), { code: "EACCES" });
    fs.rmSync(registry);
    fs.mkdirSync(registry);
    await assert.rejects(readRegistry(registry, clock, say), { name: "NotAFileError" });
    fs.rmdirSync(registry);
    // It cannot be moved, so it must not be written over either.
    fs.writeFileSync(registry, "broken");
    fs.chmodSync(folder, 0o500);
    await assert.rejects(readRegistry(registry, clock, say), { code: "EACCES" });
    fs.chmodSync(folder, 0o700);
    assert.deepEqual([fs.readFileSync(registry, "utf8"), said], ["broken", []]);
  });
});
