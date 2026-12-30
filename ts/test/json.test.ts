import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  Float,
  JsonError,
  asNumber,
  isJsonObject,
  isTruthy,
  parseJson,
  parseOpenJson,
  parsePythonJson,
  pythonJsonIn,
  pythonStr,
  writeJson,
} from "../src/os/json.ts";
import type { JsonValue } from "../src/os/json.ts";
import { coreVectors } from "./core-help.ts";
import { joined, like, vectors } from "./help.ts";

/** The text again, or null if it is refused. */
function again(text: string, indent = 0): string | null {
  let value: JsonValue;
  try {
    value = parseJson(text, vectors.limits.JSON_DEPTH_MAX);
  } catch (error) {
    assert.ok(error instanceof JsonError, String(error));
    return null;
  }
  return writeJson(value, indent);
}

describe("JSON is read and written as in paihuo.py", () => {
  for (const { parts, dump } of vectors.json) {
    const text = joined(parts);
    test(JSON.stringify(text.slice(0, 60)), () => assert.deepEqual(like(dump, again(text)), dump));
  }

  test("registry.json, byte for byte", () => {
    for (const { text, file } of vectors.registries) assert.equal(`${again(text, 2)}\n`, file);
    // What this version writes it reads again, and writes in the same way.
    for (const { file } of vectors.registries) assert.equal(`${again(file, 2)}\n`, file);
  });
});

test("the form of a value", () => {
  const value = parseJson('{"n": 5, "big": 9007199254740993, "f": 1.0, "e": 1E2, "list": [null, true]}');
  assert.ok(isJsonObject(value));
  assert.equal(value.get("n"), 5);
  assert.equal(value.get("big"), 9007199254740993n);
  assert.deepEqual([value.get("f"), value.get("e")], [new Float(1), new Float(100)]);
  assert.deepEqual(value.get("list"), [null, true]);
  assert.equal(value.get("toString"), undefined);
  for (const other of [null, [], "x", 1, true] as const) assert.equal(isJsonObject(other), false);
  assert.equal(Object.is(parseJson("-0"), 0), true);
});

test("a number with a point or an exponent is no integer", () => {
  // paihuo.py takes a time limit of 60 and refuses one of 60.0, and so do its tests.
  for (const [text, number, isInteger] of [
    ["60", 60, true],
    ["12345678901234567890", 12345678901234567000, true],
    ["60.0", 60, false],
    ["6e1", 60, false],
    ["0.5", 0.5, false],
  ] as const) {
    const value = parseJson(text);
    assert.equal(asNumber(value), number, text);
    assert.equal(typeof value === "number" || typeof value === "bigint", isInteger, text);
  }
  for (const other of [undefined, null, true, "60", [], new Map()]) assert.equal(asNumber(other), null);
});

test("an error says where, and shows nothing of the text", () => {
  // The text may be a config file with a token in the wrong place.
  for (const [text, message] of [
    ['{"a": 1,\n "token": secret}', "expected a value: line 2 column 11"],
    ['{"a": "x\ty"}', "bad text: line 1 column 7"],
    ['{"a": "x', "a text without an end: line 1 column 7"],
    ["[1 2]", "expected ',' or ']': line 1 column 4"],
    ['{"a": 1 "b"}', "expected ',' or '}': line 1 column 9"],
    ['{"a", 1}', "expected ':': line 1 column 5"],
    ["{a: 1}", "expected a name in double quotes: line 1 column 2"],
    ['{"a": 1,}', "expected a name in double quotes: line 1 column 9"],
    ["{} {}", "more text after the end: line 1 column 4"],
    ["", "expected a value: line 1 column 1"],
    ["1" + "0".repeat(4000), "a number is too long: line 1 column 1"],
    ["1e999", "a number is too large: line 1 column 1"],
    ["[".repeat(1000), "nested too deeply: line 1 column 501"],
  ] as const) {
    assert.throws(() => parseJson(text), { name: "JsonError", message });
  }
});

test("how deep a value may be can be said", () => {
  const nested = (depth: number) => "[".repeat(depth) + "]".repeat(depth);
  assert.doesNotThrow(() => parseJson(nested(500)));
  assert.doesNotThrow(() => parseJson(nested(100), 100));
  assert.throws(() => parseJson(nested(101), 100), JsonError);
  assert.throws(() => parseJson(`{"a":${nested(100)}}`, 100), JsonError);
  // Of what an agent prints, such a text counts as no JSON, unless somebody names a limit and so wants to know.
  assert.deepEqual([pythonJsonIn(nested(501)), pythonJsonIn("[", 900)], [undefined, undefined]);
  assert.ok(Array.isArray(pythonJsonIn(nested(900), 900)));
  assert.throws(() => pythonJsonIn(nested(901), 900), JsonError);
});

test("plain objects can be written too", () => {
  const answer = { exit_code: 0, stdout: "x\u2028", ignored: undefined, rows: [{ sid: "a" }], n: 10n ** 20n };
  assert.equal(writeJson(answer), '{"exit_code": 0, "stdout": "x\u2028", "rows": [{"sid": "a"}], "n": 100000000000000000000}');
  assert.equal(writeJson({ a: [], b: {}, c: new Map() }, 2), '{\n  "a": [],\n  "b": {},\n  "c": {}\n}');
  assert.equal(writeJson([3, 1.5, 1e-7, 1e21, new Float(3), new Float(-0)]), "[3, 1.5, 1e-07, 1e+21, 3.0, -0.0]");
  // NaN would be written as null by JSON.stringify(), and nobody would notice.
  for (const bad of [Number.NaN, Number.POSITIVE_INFINITY]) {
    assert.throws(() => writeJson({ bad }), RangeError);
    assert.throws(() => writeJson({ bad: new Float(bad) }), RangeError);
  }
});

test("large texts", () => {
  const rows = Array.from({ length: 50_000 }, (_, n) => [`cli-${n}`, { target: "cli:x", preview: "派活 \"x\"\n", n }]);
  const text = writeJson(Object.fromEntries(rows), 2);
  const began = performance.now();
  assert.equal(writeJson(parseJson(text), 2), text);
  const long = `"${"\\\\".repeat(5e6)}${'\\"'.repeat(1e5)}"`;
  assert.equal(parseJson(long), "\\".repeat(5e6) + '"'.repeat(1e5));
  assert.throws(() => parseJson("9".repeat(2e7)), JsonError);
  assert.throws(() => parseJson(`"${"x".repeat(2e7)}`), JsonError);
  assert.ok(performance.now() - began < 20_000);
});

test("a value as a text and as a condition, as Python has them", () => {
  for (const { json, str, true: isTrue } of coreVectors.strs) {
    assert.equal(pythonStr(parseJson(json)), str, json);
    assert.equal(isTruthy(parseJson(json)), isTrue, json);
  }
  assert.deepEqual([undefined, new Float(0), new Float(-0), 0n].map(isTruthy), [false, false, false, false]);
});

test("a call may have a number that is too large, but none that is no JSON", () => {
  const [large, small, one] = parseOpenJson("[1e999, -1e999, 1e3]") as readonly JsonValue[];
  assert.deepEqual([large, small, one].map(asNumber), [Infinity, -Infinity, 1000]);
  assert.throws(() => writeJson(large ?? null), RangeError);
  for (const bad of ["NaN", "[Infinity]", "-Infinity", "9".repeat(4001), "[".repeat(501), ""]) assert.throws(() => parseOpenJson(bad), JsonError, bad.slice(0, 20));
});

test("numbers that only Python writes count as nothing where they may come", () => {
  const text = '{"a": NaN, "b": [Infinity, -Infinity], "c": 1e999, "d": -1e999, "e": 1.5, "f": -1}';
  assert.equal(writeJson(parsePythonJson(text)), '{"a": null, "b": [null, null], "c": null, "d": null, "e": 1.5, "f": -1}');
  assert.throws(() => parseJson(text), JsonError);
  for (const bad of ["Nan", "-NaN", "NaN1", "Infinit", "- Infinity", "+Infinity", "[NaN"]) {
    assert.throws(() => parsePythonJson(bad), JsonError, bad);
  }
});
