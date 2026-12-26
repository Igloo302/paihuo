import assert from "node:assert/strict";
import { existsSync, mkdirSync, rmSync, writeFileSync } from "node:fs";
import { test } from "node:test";

import { inboundTurns, withInbound } from "../src/core/inbound.ts";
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
