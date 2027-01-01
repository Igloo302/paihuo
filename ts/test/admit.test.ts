import assert from "node:assert/strict";
import * as fs from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

import { Key, isOwnPage, keyFile, readOrCreateKey, withoutKey } from "../src/ingress/admit.ts";
import { folder } from "./help.ts";
import { httpVectors } from "./http-help.ts";

const said: string[] = [];
const say = (line: string): void => void said.push(line);
const modeOf = (path: string): number => fs.statSync(path).mode & 0o777;

test("who has the key", () => {
  for (const { key, header, opens } of httpVectors.keys) {
    assert.equal(new Key(key).opens(header), opens, String(header));
  }
  assert.deepEqual(["\u6d3e-key", "\u6d3e-ke", ""].map((text) => new Key("\u6d3e-key").is(text)), [true, false, false]);
  // An empty key stops the start. If it ever does not, it opens nothing.
  for (const header of ["", "Bearer", "Bearer ", null]) assert.equal(new Key("").opens(header), false);
});

test("a line for stderr has no key, however it is written", () => {
  for (const key of ["ab+cd/ef==", "it's 100%", "\u6d3e.*\u{1f600}(", "a-b_c~d.e"]) {
    const every = [...Buffer.from(key)].map((byte) => `%${byte.toString(16).padStart(2, "0")}`).join("");
    const written = [key, encodeURIComponent(key), encodeURI(key), every, every.toUpperCase(), key.replaceAll(" ", "+")];
    for (const one of written) {
      assert.equal(withoutKey(key)(`GET /${one}?key=${one}&x=1`), "GET /[key]?key=[key]&x=1", one);
    }
    const others = ["", "GET /show?sid=cli-1%20&x=%E6%B4%BE+%", "\u6d3e \u{1f600}"];
    for (const line of others) assert.equal(withoutKey(key)(line), line);
  }
  const long = "a+/7".repeat(16_000); // As long as a header may be.
  assert.equal(withoutKey(long)(`GET /${encodeURIComponent(long)} HTTP/1.1`), "GET /[key] HTTP/1.1");
});

test("the web pages that may call /mcp", () => {
  for (const { origin, host, good } of httpVectors.pages) assert.equal(isOwnPage(origin, host), good, `${origin} at ${host}`);
});

test("a new key is long, private, and the same from then on", async (t) => {
  const place = folder(t);
  const key = await readOrCreateKey(place, say);
  assert.match(key, /^[\w-]{43}$/);
  const path = join(place, "api-key.txt");
  assert.equal(fs.readFileSync(path, "utf8"), `${key}\n`);
  assert.equal(keyFile(place), path);
  assert.equal(modeOf(path), 0o600);
  assert.equal(await readOrCreateKey(place, say), key);
  assert.notEqual(await readOrCreateKey(folder(t), say), key);
});

test("a key that others may read is made private, and stays the same", async (t) => {
  const place = folder(t);
  const path = join(place, "api-key.txt");
  fs.writeFileSync(path, " \u6d3e-key \r\n\n");
  for (const mode of [0o644, 0o640, 0o604, 0o400]) {
    fs.chmodSync(path, mode);
    assert.equal(await readOrCreateKey(place, say), "\u6d3e-key");
    assert.equal(modeOf(path), mode === 0o400 ? 0o400 : 0o600);
  }
  assert.deepEqual(said, []);
});

test("a key that is no key stops the start, and stays as it is", async (t) => {
  const path = join(folder(t), "api-key.txt");
  const place = join(path, "..");
  const [large, broken] = ["k".repeat(1e6), "\xff\xfe"];
  const cases = [["", "is empty"], [" \n", "is empty"], [broken, "is not UTF-8"], [large, "is too large"]];
  for (const [bytes = "", words] of cases) {
    fs.writeFileSync(path, bytes, "latin1");
    const error = { name: "StartError", message: `api-key.txt ${words}` };
    await assert.rejects(readOrCreateKey(place, say), error);
    assert.equal(fs.readFileSync(path, "latin1"), bytes);
  }
  fs.rmSync(path);
  fs.mkdirSync(path);
  await assert.rejects(readOrCreateKey(place, say), { message: "api-key.txt is not a file" });
  fs.rmdirSync(path);
  fs.symlinkSync("nowhere", path);
  await assert.rejects(readOrCreateKey(place, say), { message: "api-key.txt is a link to a file that is not there" });
  assert.ok(!fs.existsSync(join(place, "nowhere")));
});
