import assert from "node:assert/strict";
import { describe, test } from "node:test";

import * as text from "../src/os/text.ts";
import { joined, like, vectors } from "./help.ts";

describe("texts are read as paihuo.py reads them", () => {
  for (const vector of vectors.texts) {
    test(vector.name, () => {
      const given = joined(vector.parts);
      const lines = text.splitLines(given);
      assert.equal(text.countCharacters(given), vector.length);
      assert.equal(lines.length, vector.lines);
      assert.deepEqual(like(vector.joined, lines.join("\n")), vector.joined);
      assert.deepEqual(like(vector.strip, text.strip(given)), vector.strip);
      assert.deepEqual(like(vector.result, text.resultOf(given)), vector.result);
      assert.deepEqual(like(vector.one_line, text.oneLine(given)), vector.one_line);
      assert.deepEqual(like(vector.conclusion, text.conclusionLine(given)), vector.conclusion);
      assert.deepEqual(like(vector.clean, given.toWellFormed()), vector.clean);
      assert.deepEqual(like(vector.repr, text.pythonRepr(given)), vector.repr);
      vectors.cuts.forEach((count, index) => {
        const [start, end] = [vector.starts[index] ?? null, vector.ends[index] ?? null];
        assert.deepEqual(like(start, text.firstCharacters(given, count)), start, `first ${count}`);
        assert.deepEqual(like(end, text.lastCharacters(given, count)), end, `last ${count}`);
      });
    });
  }
});

describe("bytes of a log", () => {
  for (const vector of vectors.bytes) {
    test(vector.name, () => {
      assert.equal(text.logText(Buffer.from(vector.base64, "base64")), vector.text);
    });
  }

  test("text that has to be right is refused if it is not", () => {
    assert.equal(text.strictText(Buffer.from("\ufeff派活")), "\ufeff派活");
    assert.equal(text.strictText(Buffer.from([0x61, 0xff])), null);
    assert.equal(text.strictText(Buffer.from([0xed, 0xa0, 0xbd])), null);
  });
});

test("the sids of this paihuo", () => {
  for (const { sid, local } of vectors.sids) assert.equal(text.isLocalSid(sid), local, JSON.stringify(sid));
});

test("a long text does not take long", () => {
  // Each of them takes minutes if every space or every line is looked at again and again.
  const began = performance.now();
  for (const given of [" ".repeat(3e6) + "x" + " ".repeat(3e6), "\n".repeat(3e6), "\u2028 x".repeat(1e6)]) {
    text.strip(given);
    text.oneLine(given);
    text.resultOf(given);
    text.firstCharacters(given, 6000);
    text.lastCharacters(given, 6000);
  }
  assert.ok(performance.now() - began < 20_000);
});
