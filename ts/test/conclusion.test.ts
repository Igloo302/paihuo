import assert from "node:assert/strict";
import * as fs from "node:fs";
import { describe, test } from "node:test";

import { conclusionOf, extractOf, jsonFieldWords } from "../src/core/conclusion.ts";
import { Logs } from "../src/core/logs.ts";
import { coreVectors, entryOf, installation, value } from "./core-help.ts";

const root = process.getuid?.() === 0;

test("the words of a field in what an agent has printed", async () => {
  for (const { text, path, words } of coreVectors.fields) {
    assert.equal(await jsonFieldWords(text, path), words, JSON.stringify([text, path]));
  }
});

test("a search through very many lines lets others in between", async () => {
  let [turns, isOver] = [0, false];
  const other = (): void => {
    turns += 1;
    if (!isOver) setImmediate(other);
  };
  setImmediate(other);
  assert.equal(await jsonFieldWords(`${"{}{}\n".repeat(500_000)}{"a": "x"}`, "a"), "x");
  isOver = true;
  assert.ok(turns >= 5, String(turns)); // About 50 on a fast computer, and one without a pause.
});

test("where a config says that the conclusion is", () => {
  assert.deepEqual(extractOf("last-line"), { kind: "last-line" });
  assert.deepEqual(extractOf("json-field: a.0.b\u3000"), { kind: "json-field", path: "a.0.b" });
  for (const bad of ["", "json-field:", "json-field: ", "Last-line", " last-line", null, undefined, 5, ["last-line"]]) {
    assert.equal(extractOf(bad), null, String(bad));
  }
});

describe("the conclusion of a session that is over", () => {
  test("is the one that Python finds", async (t) => {
    for (const { entry, log, conclusion } of coreVectors.conclusions) {
      const { folder, say, said } = installation(t, null, log === null ? {} : { "cli-x.md": log });
      const found = await conclusionOf("cli-x", entryOf(JSON.parse(entry) as object), new Logs(folder), say);
      assert.deepEqual(found, value(conclusion), entry);
      assert.deepEqual(said, []);
    }
  });

  test("a log that cannot be read is named, and the entry counts", { skip: root }, async (t) => {
    const { folder, say, said, log } = installation(t, null, { "acp-x.md": "RESULT: from the log" });
    fs.chmodSync(log("acp-x.md"), 0o000);
    const logs = new Logs(folder);
    for (const [sid, words] of [
      ["acp-x", "Permission denied"],
      ["acp-\0", "null bytes"],
      [`acp-${"n".repeat(300)}`, "File name too long"],
    ] as const) {
      assert.equal(await conclusionOf(sid, entryOf({ kind: "acp", result: "words" }), logs, say), "words");
      const line = said.pop() ?? "";
      assert.ok(line.startsWith("cannot read the log of 'acp-") && line.includes(words), line);
    }
    assert.equal(await conclusionOf("acp-x", entryOf({ kind: "acp" }), logs, say), null);
  });
});

describe("the log of a session", () => {
  test("has other line ends and broken bytes repaired", async (t) => {
    const { folder, log } = installation(t, null);
    const logs = new Logs(folder);
    assert.equal(await logs.read("cli-x"), "");
    fs.writeFileSync(log("cli-x.md"), Buffer.from("61 0d 0a ff 0d 62".replaceAll(" ", ""), "hex"));
    assert.equal(await logs.read("cli-x"), "a\n\ufffd\nb");
  });

  test("only the end of a very large one is read, from the start of a line", async (t) => {
    const { folder } = installation(t, null, { "cli-x.md": "RESULT: first\nnot RESULT: this\nRESULT: last\n" });
    assert.equal(await new Logs(folder, 28).read("cli-x"), "RESULT: last\n");
    assert.equal(await new Logs(folder, 5).read("cli-x"), "RESUL");
    assert.equal(await new Logs(folder, 43).read("cli-x"), "not RESULT: this\nRESULT: last\n");
    assert.equal(await new Logs(folder, 44).read("cli-x"), "RESULT: first\nnot RESULT: this\nRESULT: last\n");
  });

  test("of a last line that is longer than that, the start is read and not the end", async (t) => {
    const { folder, log } = installation(t, null);
    const read = async (text: string, most: number): Promise<string> => {
      fs.writeFileSync(log("cli-x.md"), text);
      return new Logs(folder, most).read("cli-x");
    };
    for (const end of ["", "\n", "\r\n", "\n \n\t\n"]) {
      for (const before of ["", "\n", "first\n", "first\r", "first\r\n"]) assert.equal(await read(`${before}one long line${end}`, 7), "one lon", JSON.stringify([before, end]));
    }
    assert.equal(await read(`first\n${"派活".repeat(200_000)}\n`, 8), "派活"); // No half character.
    assert.equal(await read("one long line\nx\n", 7), "x\n"); // It is not the last one.
    for (const blank of [" \n", "\n"]) assert.equal((await read(blank.repeat(20), 7)).trim(), "");
  });

  test("of a very large one the start is read too", async (t) => {
    const { folder, log } = installation(t, null, { "cli-x.md": "first\r\nRESULT: last\n", "cli-x.stderr.log": "one\ntwo\n" });
    const all = { start: "first\nRESULT: last\n", end: "first\nRESULT: last\n" };
    assert.deepEqual(await new Logs(folder).readBoth("cli-x"), all);
    assert.deepEqual(await new Logs(folder, 15).readBoth("cli-x"), { ...all, end: "RESULT: last\n" });
    assert.deepEqual(await new Logs(folder, 5).readBoth("cli-x", "errors"), { start: "one\ntwo\n", end: "two\n" });
    assert.deepEqual(await new Logs(folder).readBoth("cli-none"), { start: "", end: "" });
    fs.writeFileSync(log("cli-x.md"), `${"x".repeat(1_500_000)}\nlast\n`);
    const { start, end } = await new Logs(folder, 10).readBoth("cli-x");
    assert.deepEqual([start.length, end], [1_000_000, "last\n"]);
    assert.equal((await new Logs(folder).readBoth("cli-x")).start.length, 1_500_006); // Of this one it is all.
  });

  test("makes room for the next one, and a program that still writes to the old one does no harm", async (t) => {
    const { folder, log } = installation(t, null, { "cli-x.md": "old\n", "cli-x.stderr.log": "old\n" });
    const [logs, fd] = [new Logs(folder), fs.openSync(log("cli-x.md"), "a")];
    await logs.clear("cli-x");
    fs.writeSync(fd, "late\n");
    fs.closeSync(fd);
    assert.deepEqual([await logs.has("cli-x"), fs.readdirSync(log(""))], [false, []]);
    await logs.clear("cli-x"); // Nothing there is fine, too.
    await logs.checkOutput("cli-x");
    assert.deepEqual(fs.readdirSync(log("")), []); // That was only a look.
  });

  test("a sid is put before the ending as it is, as in Python", (t) => {
    const { folder } = installation(t, null);
    const logs = new Logs(folder);
    assert.equal(logs.output("cli-1"), `${folder}/logs/cli-1.md`);
    assert.equal(logs.errors("cli-1"), `${folder}/logs/cli-1.stderr.log`);
    assert.equal(logs.output("/x"), "/x.md");
    assert.equal(logs.output("a/../b"), `${folder}/logs/a/../b.md`);
  });
});
