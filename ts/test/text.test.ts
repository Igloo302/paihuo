import assert from "node:assert/strict";
import { describe, test } from "node:test";

import * as text from "../src/os/text.ts";
import { joined, like, vectors, workedMs } from "./help.ts";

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

test("without the white space at the end only", () => {
  for (const vector of vectors.texts) {
    const given = `${joined(vector.parts).slice(0, 5000)}`;
    assert.equal(text.strip(text.stripEnd(given)), text.strip(given), vector.name);
    assert.equal(text.stripEnd(`x${given}`), `x${given}`.slice(0, text.stripEnd(`x${given}`).length));
  }
  const lines = ["\n\n", "\n x\n \n\n", "x", "x\u2028"].map((given) => text.stripEnd(given, "\n"));
  assert.deepEqual(lines, ["", "\n x\n ", "x", "x\u2028"]);
  assert.deepEqual([" a \u3000\x1c\n", " \t", "", "a\ufeff"].map((given) => text.stripEnd(given)), [" a", "", "", "a\ufeff"]);
});

test("the last line, and the last conclusion, are those of a text that is taken apart line by line", () => {
  const pieces = ["RESULT:", "RESULT: a", " ", "\t", "x", "xRESULT:", "\n", "\r\n", "\r", "\x0b", "\x1c", "\x85", "\u2028", "\u3000", "\ufeff", "派活"];
  let seed = 7;
  const roll = (): number => (seed = (seed * 16_807) % 2_147_483_647);
  for (let n = 0; n < 20_000; n += 1) {
    const given = Array.from({ length: roll() % 9 }, () => pieces[roll() % pieces.length]).join("");
    const lines = text.splitLines(given).map(text.strip);
    assert.equal(text.lastLine(given), lines.findLast((line) => line !== "") ?? null, JSON.stringify(given));
    const said = lines.findLast((line) => line.startsWith("RESULT:"));
    assert.equal(text.resultOf(given), said === undefined ? null : text.strip(said.slice("RESULT:".length)), JSON.stringify(given));
  }
});

test("the end of a log is found without a look at the millions of lines before it", () => {
  const [before, after] = [`${"y\n".repeat(15_000_000)}last`, `RESULT: x\n${"y\n".repeat(15_000_000)}`];
  const began = workedMs();
  assert.deepEqual([text.lastLine(before), text.resultOf(before), text.resultOf(after)], ["last", null, "x"]);
  const worked = workedMs() - began;
  assert.ok(worked < 400, `${worked} ms`); // About 20 on a fast computer.
});

test("the sids of this paihuo", () => {
  for (const { sid, local } of vectors.sids) assert.equal(text.isLocalSid(sid), local, JSON.stringify(sid));
});

test("a number is written in digits, and in no others than these ten", () => {
  const good = ["0", "007", "9".repeat(4000)];
  const bad = ["", " 1", "1 ", "1\n", "+1", "-1", "1.0", "1e3", "\u0663", "\u00b2", "9".repeat(4001)];
  assert.deepEqual([...good, ...bad].filter(text.isDigits), good);
});

test("a long text does not take long", () => {
  // Each of them takes minutes if every space or every line is looked at again and again.
  const began = performance.now();
  for (const given of [" ".repeat(3e6) + "x" + " ".repeat(3e6), "\n".repeat(3e6), "\u2028 x".repeat(1e6)]) {
    text.strip(given);
    text.stripEnd(`${given}x`, given[0]);
    text.oneLine(given);
    text.resultOf(given);
    text.firstCharacters(given, 6000);
    text.lastCharacters(given, 6000);
  }
  assert.ok(performance.now() - began < 20_000);
});
