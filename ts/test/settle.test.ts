import assert from "node:assert/strict";
import * as fs from "node:fs";
import { describe, test } from "node:test";
import type { TestContext } from "node:test";

import { Logs } from "../src/core/logs.ts";
import { settleSessions } from "../src/core/settle.ts";
import { Store } from "../src/core/store.ts";
import { coreVectors, installation, logFiles } from "./core-help.ts";

async function settled(t: TestContext, registry: string | object, logs: Record<string, string> = {}) {
  const place = installation(t, registry, logs);
  const store = await Store.open(place.registry, { clock: place.clock, say: place.say });
  const changes: string[] = [];
  store.on(({ sid, why }) => changes.push(`${sid} ${why}`));
  await settleSessions(store, new Logs(place.folder), place.clock, place.say);
  await store.saved();
  return { ...place, store, changes };
}

describe("what a stop or a crash has left", () => {
  for (const vector of coreVectors.folders) {
    test(`is settled as Python does it: ${vector.name}`, async (t) => {
      const { readRegistry, said } = await settled(t, vector.registry, logFiles(vector.logs));
      assert.equal(readRegistry(), vector.settled);
      assert.equal(said.map((line) => `${line}\n`).join(""), vector.said);
    });
  }

  test("a second start finds nothing to do", async (t) => {
    const vector = coreVectors.folders[0];
    assert.ok(vector);
    const { changes, readRegistry } = await settled(t, vector.settled, logFiles(vector.logs));
    // As in Python, a conversation with a remote agent is looked at each time: it never expires.
    assert.deepEqual([changes, readRegistry()], [[], vector.settled]);
  });

  test("only a turn that was cut off is told as an end", async (t) => {
    const { changes } = await settled(t, {
      sessions: {
        "acp-runs": { kind: "acp", activity: "processing" },
        "acp-idle": { kind: "acp", activity: "waiting_for_input", settled: true },
        "acp-over": { kind: "acp", activity: "done", expired: true, settled: true },
        "island": { target: "claude", activity: "processing" },
      },
    });
    assert.deepEqual(changes, ["acp-runs end", "acp-idle expire"]);
  });

  test("odd fields of an A2A client stop no start", async (t) => {
    const lists = [5, [], ["x"], [{ state: "completed" }], [{}]];
    const inbound = [5, "x", [], {}, ...lists.map((turns) => ({ turns }))];
    const entries = inbound.map((given, n) => [`acp-${n}`, { kind: "acp", activity: "processing", inbound: given }]);
    const { store } = await settled(t, { sessions: Object.fromEntries(entries) });
    for (const [n, given] of inbound.entries()) {
      const entry = store.get(`acp-${n}`);
      assert.equal(entry?.get("result"), "FAIL paihuo restarted");
      assert.equal(JSON.stringify(plain(entry?.get("inbound"))), JSON.stringify(given));
    }
  });

  test("a log that cannot be read stops no start", async (t) => {
    const place = installation(t, { sessions: { "acp-x": { kind: "acp", result: "words" }, "acp-y": { kind: "acp" } } });
    fs.mkdirSync(place.log("acp-x.md"));
    fs.writeFileSync(place.log("acp-y.md"), "RESULT: fine");
    const store = await Store.open(place.registry, { clock: place.clock, say: place.say });
    await settleSessions(store, new Logs(place.folder), place.clock, place.say);
    assert.deepEqual([store.get("acp-x")?.get("result"), store.get("acp-y")?.get("result")], ["words", "fine"]);
    assert.deepEqual(place.said, ["cannot read the log of 'acp-x': acp-x.md is not a file"]);
  });
});

function plain(value: unknown): unknown {
  if (value instanceof Map) return Object.fromEntries([...value].map(([key, item]) => [key, plain(item)]));
  return Array.isArray(value) ? value.map(plain) : value;
}
