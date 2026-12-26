/** Agents that say very much: others do not wait for that, and the conclusion is still the right one. */

import assert from "node:assert/strict";
import { test } from "node:test";

import { showAnswer } from "../src/core/show.ts";
import { runner, talker } from "./cli-help.ts";
import { PYTHON, longestMs } from "./help.ts";

/** So many bytes of a line, again and again. */
const many = (line: string, bytes: number): string => `yes '${line}' | head -c ${bytes}; echo`;

test("millions of lines that are no JSON keep nobody else waiting", async (t) => {
  const fields = { new: [], session_id: "json-field:id", extract: "json-field:text", error: "json-field:error" };
  const says = (line: string): string => `${many(line, 2_000_000)}; echo '{"id": "s-1", "text": "done"}'`;
  const lines = ["y", "{}{}"]; // The first is told by its ends. The other one has to be read.
  const place = await runner(t, lines.map((line, n) => talker(`says-${n}`, says(line), fields)));
  for (const [n, line] of lines.entries()) {
    const sid = await place.start(`says-${n}`);
    const { result, activity } = await longest(line, () => place.over(sid));
    assert.deepEqual([activity, result], ["done", "done"], line);
    const entry = place.store.get(sid);
    assert.ok(entry);
    const { body } = await longest(line, () => showAnswer(sid, entry, place.parts.logs, false, null, 0));
    assert.equal(JSON.parse(String(body["stdout"])).markdown, "done");
    await longest(line, () => place.cli.send(sid, "again"));
    await place.cli.stop(sid);
    assert.equal(place.field(sid, "session"), "s-1");
  }
});

/** What the work gives. It must not keep others waiting. */
async function longest<T>(what: string, work: () => Promise<T>): Promise<T> {
  const found = work();
  const ms = await longestMs(found);
  assert.ok(ms < 1000, `${what}: ${ms} ms`); // About 30 on a fast computer.
  return found;
}

test("of a last line of 40 MB its first 2,000,000 characters are the conclusion", async (t) => {
  const xs = "' + 'x' * 40_000_000 + '"; // In a program for Python, which is faster than the tools of the shell.
  const texts = { open: String.raw`one\nlast ${xs}`, ended: String.raw`one\nlast ${xs}\n \n`, result: String.raw`RESULT: last ${xs}\n` };
  const args = (text: string): string[] => ["-c", `print('${text}', end='')`];
  const place = await runner(t, Object.entries(texts).map(([name, text]) => ({ name, cmd: PYTHON, args: args(text), extract: "last-line" })));
  for (const name of Object.keys(texts)) {
    const sid = await place.start(name);
    const { result, activity } = await place.over(sid);
    // Not all of it: it would be in every write of registry.json, and in every list.
    assert.deepEqual([activity, String(result) === `last ${"x".repeat(1_999_995)}`], ["done", true], `${name}: ${String(result).slice(0, 20)}`);
    const shown = await showAnswer(sid, place.store.get(sid) ?? assert.fail(), place.parts.logs, false, null, 0);
    assert.match(String(shown.body["stdout"]), /"text": "(RESULT: )?last xxx/);
  }
});

test("of a long output that is JSON, the preview has the words of the agent", async (t) => {
  const says = `echo '{"id": "s-1"}'; ${many('{"type": "message", "usage": {"in": 1, "out": 2}}', 33_000_000)}; echo '{"text": "the first words"}'`;
  const place = await runner(t, [talker("json", says, { new: [], session_id: "json-field:id", extract: "json-field:text" })]);
  const sid = await place.start("json");
  const { result, preview } = await place.over(sid);
  assert.deepEqual([result, preview], ["the first words", "the first words"]);
});
