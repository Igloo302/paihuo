import assert from "node:assert/strict";
import { existsSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { test } from "node:test";

import { afterMistake, contextOf, inboundField, inboundText, inboundTurn, inboundTurns, withInbound } from "../src/core/inbound.ts";
import { Logs } from "../src/core/logs.ts";
import { withFields } from "../src/core/frozen.ts";
import type { Fields } from "../src/core/frozen.ts";
import { cliVectors, plain } from "./cli-help.ts";
import { entryOf, installation } from "./core-help.ts";

const SID = "cli-x";

test("a turn of an A2A client begins and ends as in Python", async (t) => {
  for (const { entry: given, fields: change, logs: files, after, left } of cliVectors.inbound) {
    const place = installation(t, null, Object.fromEntries(Object.entries(files).map(([name, text]) => [`${SID}${name}.md`, text])));
    const [logs, entry] = [new Logs(place.folder), entryOf(JSON.parse(given) as object)];
    const fields = Object.fromEntries(entryOf(JSON.parse(change) as object)) as Fields;
    const number = inboundTurns(entry).length;
    if (fields["activity"] === "processing" && number > 0) await logs.keep(SID, number);
    const found = withFields(entry, await withInbound(SID, entry, fields, logs, place.clock));
    assert.deepEqual(plain(found), JSON.parse(after), change);
    assert.deepEqual(["", ".1", ".2"].filter((name) => existsSync(place.log(`${SID}${name}.md`))), left);
  }
});

test("a log that cannot be read makes no failure of a turn", async (t) => {
  const place = installation(t, null);
  mkdirSync(place.log(`${SID}.md`));
  const inbound = { context: "c", turns: [{ state: "working" }] };
  const entry = entryOf({ target: "cli:x", kind: "cli", extract: "last-line", inbound });
  const logs = new Logs(place.folder);
  const after = await withInbound(SID, entry, { activity: "done", result: "FAIL: 0" }, logs, place.clock);
  const [turn] = inboundTurns(withFields(entry, after));
  assert.equal((plain(turn) as { state: string }).state, "completed");
});

test("the log that was set aside comes back if the next turn cannot begin", async (t) => {
  const place = installation(t, null, { "cli-x.md": "one\n" });
  const logs = new Logs(place.folder);
  assert.equal(await logs.keep(SID, 1), true);
  assert.deepEqual([await logs.read(SID), await logs.read(`${SID}.1`)], ["", "one\n"]);
  await logs.putBack(SID, 1);
  assert.deepEqual([await logs.read(SID), await logs.read(`${SID}.1`)], ["one\n", ""]);
  writeFileSync(place.log("cli-x.1.md"), "older\n");
  assert.equal(await logs.keep(SID, 1), false); // Python keeps the first one, too.
  assert.deepEqual([await logs.read(SID), await logs.read(`${SID}.1`)], ["one\n", "older\n"]);
  rmSync(place.log("cli-x.md"));
  assert.equal(await logs.keep(SID, 2), false);
});

test("odd fields of an A2A client change nothing", async (t) => {
  const place = installation(t, null);
  const logs = new Logs(place.folder);
  for (const inbound of [undefined, null, 5, "x", [], {}, { turns: 5 }, { turns: [] }, { turns: ["x"] }, { turns: [{ state: "completed" }] }]) {
    const entry = entryOf({ kind: "cli", ...(inbound === undefined ? {} : { inbound }) });
    const fields = { activity: "done", result: "x" };
    assert.deepEqual(await withInbound(SID, entry, fields, logs, place.clock), fields, JSON.stringify(inbound));
  }
});

test("what a client knows a session by, and what an entry may have instead", (t) => {
  const { clock } = installation(t, null);
  const field = (note: string | null) => inboundField({ context: "c", note }, clock);
  assert.deepEqual([...field("a note").keys()], ["context", "note", "turns"]);
  const entry = withFields(undefined, { inbound: field(null) });
  assert.deepEqual([contextOf(entry), inboundTurn(entry, 1)?.state, inboundTurn(entry, 2)], [{ context: "c", note: null }, "working", undefined]);
  assert.equal(inboundTurn(entry, 1)?.changed, new Date(clock.date()).toISOString());
  const good = { state: "completed", changed: "x" };
  for (const inbound of [null, 5, {}, { turns: [good] }, { context: 5, turns: [good] }, { context: "c" }, { context: "c", turns: [] }]) {
    assert.equal(contextOf(entryOf({ inbound })), undefined, JSON.stringify(inbound));
  }
  assert.deepEqual(contextOf(entryOf({ inbound: { context: "c", note: 5, turns: [5] } })), { context: "c", note: null });
  // Another version may know more states. Nobody can tell what they mean.
  for (const turn of [5, {}, { state: "completed" }, { state: "paused", changed: "x" }, { state: 5, changed: "x" }]) {
    assert.equal(inboundTurn(entryOf({ inbound: { context: "c", turns: [turn] } }), 1), undefined, JSON.stringify(turn));
  }
  const old = inboundTurn(entryOf({ extract: "last-line", inbound: { turns: [{ ...good, size: "5", result: null }] } }), 1);
  assert.deepEqual(old, { state: "completed", result: "", changed: "x", size: Infinity, extract: "last-line" });
});

test("after a mistake of ours the turn that runs has failed, and one that was over stays as it was", (t) => {
  const { clock } = installation(t, null);
  const fields = { activity: "failed", result: "FAIL internal error", expired: true, settled: true };
  for (const entry of [undefined, entryOf({}), entryOf({ inbound: { context: "c", turns: [{ state: "completed" }] } }), entryOf({ inbound: { context: "c", turns: [5] } })]) {
    assert.deepEqual(afterMistake(entry, clock), fields);
  }
  const both = [{ state: "completed" }, { state: "working", result: "", changed: "x" }];
  const { inbound = null, ...others } = afterMistake(entryOf({ inbound: { context: "c", turns: both } }), clock);
  const changed = new Date(clock.date()).toISOString();
  assert.deepEqual([others, plain(inbound)], [fields, { context: "c", turns: [both[0], { state: "failed", result: "FAIL internal error", changed }] }]);
});

test("of a very long text only the end is read, and that is told", async (t) => {
  const place = installation(t, null, { "cli-x.md": "one two three\nlate", "cli-x.1.md": '{"n": 1}\n{"out": "fine"}\n{"n": 2}\n' });
  const logs = new Logs(place.folder, 20);
  const entry = entryOf({ inbound: { context: "c", turns: [{}, {}] } });
  const said = (number: number, size: number, extract: string) => {
    return inboundText(SID, number, { state: "completed", result: "", changed: "x", size, extract }, entry, logs);
  };
  assert.deepEqual(await said(2, 13, "last-line"), { text: "one two three", cut: false });
  assert.deepEqual(await said(1, 34, "last-line"), { text: '": "fine"}\n{"n": 2}', cut: true });
  assert.deepEqual(await said(1, 25, "json-field:out"), { text: "fine", cut: false }); // Nothing of that is missing.
  assert.deepEqual(await said(1, 34, "json-field:out"), { text: '": "fine"}\n{"n": 2}', cut: true });
  rmSync(place.log("cli-x.1.md"));
  assert.deepEqual(await said(1, 34, "last-line"), { text: "", cut: false }); // What is there now is of the turn after it.
});
