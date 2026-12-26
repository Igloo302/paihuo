import assert from "node:assert/strict";
import * as fs from "node:fs";
import { describe, test } from "node:test";

import { conclusionOf, extractOf, jsonFieldWords } from "../src/core/conclusion.ts";
import { Logs } from "../src/core/logs.ts";
import { coreVectors, entryOf, installation, value } from "./core-help.ts";

const root = process.getuid?.() === 0;

test("the words of a field in what an agent has printed", () => {
  for (const { text, path, words } of coreVectors.fields) {
    assert.equal(jsonFieldWords(text, path), words, JSON.stringify([text, path]));
  }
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
    const { folder, log } = installation(t, null, { "cli-x.md": "RESULT: first\nnot RESULT: this\nRESULT: last\n" });
    assert.equal(await new Logs(folder, 28).read("cli-x"), "RESULT: last\n");
    assert.equal(await new Logs(folder, 5).read("cli-x"), "");
    assert.equal(await new Logs(folder, 43).read("cli-x"), "not RESULT: this\nRESULT: last\n");
    assert.equal(await new Logs(folder, 44).read("cli-x"), "RESULT: first\nnot RESULT: this\nRESULT: last\n");
    fs.writeFileSync(log("cli-x.md"), "one line without an end");
    assert.equal(await new Logs(folder, 7).read("cli-x"), "an end".padStart(7));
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
