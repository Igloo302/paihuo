/** How a wait on another machine is cut into questions. What comes of it is in node-sessions.test.ts. */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { failed } from "../src/core/node-answers.ts";
import type { Told } from "../src/core/node-answers.ts";
import { PACE } from "../src/core/node-question.ts";
import type { NodeQuestion } from "../src/core/node-question.ts";
import { NodeWatch, waits } from "../src/core/node-waits.ts";
import type { WaitMeans } from "../src/core/node-waits.ts";
import type { Route } from "../src/core/nodes.ts";
import { endForAll } from "../src/os/clock.ts";
import type { Clock } from "../src/os/clock.ts";
import { isJsonObject, parseJson, writeJson } from "../src/os/json.ts";
import type { JsonObject } from "../src/os/json.ts";
import { nodeVectors } from "./node-help.ts";
import type { Step } from "./node-help.ts";

const ROUTE: Route = { node: { name: "box", url: "http://127.0.0.1:9/", tokenEnv: null, tokenFile: "x", allowHttp: false }, name: "cli-1" };

const fail = (error: unknown): never => assert.fail(String(error));

function objectOf(value: object): JsonObject {
  const found = parseJson(JSON.stringify(value));
  assert.ok(isJsonObject(found));
  return found;
}

/** Time that passes only when somebody waits for it, and a node that does one step after the other. The last one repeats. */
function stage(steps: readonly Step[]) {
  let now = 0;
  const asked: number[][] = [];
  const left = [...steps];
  const clock: Clock = {
    now: () => now,
    date: () => now,
    after: (ms, call) => {
      now += ms;
      call();
      return () => undefined;
    },
  };
  const ask = async ({ node }: Route, { path, limitMs, connectMs = 0 }: NodeQuestion): Promise<Told> => {
    const seconds = Number(/^\/wait\?sid=\w+-1&timeout=(\d+)$/.exec(path)?.[1]);
    asked.push([now / 1000, seconds, limitMs / 1000, connectMs / 1000]);
    const [took, step] = (left.length > 1 ? left.shift() : left[0]) ?? assert.fail("no step");
    now += (took ?? seconds) * 1000;
    if (step[0] === "fault") return failed(node, step[1], step[2], "", step[3]);
    return { status: step[0], said: objectOf(step[1]), isFromNode: true, again: false };
  };
  const means: WaitMeans = { clock, pace: PACE, ask };
  return { means, asked, now: () => now };
}

test("the questions of a wait are those of the Python version, and so is what comes of them", async () => {
  for (const { timeout, steps, asked, told, took } of nodeVectors.waits) {
    const { means, asked: ours, now } = stage(steps);
    const found: [number, string, boolean][] = [];
    for await (const { status, said, again } of waits(means, ROUTE, timeout * 1000, new AbortController().signal)) found.push([status, writeJson(said), again]);
    const what = JSON.stringify([timeout, steps]);
    assert.deepEqual(ours, asked, what);
    assert.deepEqual(found, told, what);
    assert.equal(now() / 1000, took, what);
  }
});

describe("the rows of a watch", () => {
  const running = [200, { activity: "processing", timed_out: true }] as const;

  test("tell what the node has said last, and the watch when nobody is asked any more", async () => {
    const { means } = stage([[1, running], [1, ["fault", 502, "node unreachable", true]], [1, [200, { activity: "done", duration_sec: 2, attention: "x", error: "", more: 1 }]]]);
    const watch = new NodeWatch(means, new Map([["box/cli-1", ROUTE], ["old/cli-1", null]]), 600_000, endForAll(), fail);
    const seen: unknown[] = [];
    const row = (): unknown => JSON.parse(writeJson(watch.row("box/cli-1")));
    assert.deepEqual([row(), watch.isOpen], [{ sid: "box/cli-1", activity: null, duration_sec: null, process_exit_code: null, error: "no answer from node" }, true]);
    const { promise, resolve } = Promise.withResolvers<void>();
    watch.on(() => {
      seen.push(row());
      resolve();
    });
    await promise;
    assert.deepEqual([seen, watch.isOpen], [[{ sid: "box/cli-1", activity: "done", duration_sec: 2, process_exit_code: null, attention: "x" }], false]);
    assert.deepEqual(JSON.parse(writeJson(watch.row("old/cli-1"))), { sid: "old/cli-1", activity: null, duration_sec: null, process_exit_code: null, error: "node is gone" });
  });

  test("of a session on Vibe Island there is no end after one word that it is not known", async () => {
    const lost = [404, { error: "sid not found" }] as const;
    // It is there again after 15 s and after 30 s. Each time the 15 s of the node begin anew.
    const { means, now } = stage([[0, lost], [14, running], [0, lost], [14, running], [0, lost]]);
    const watch = new NodeWatch(means, new Map([["box/isl-1", { ...ROUTE, name: "isl-1" }]]), 600_000, endForAll(), fail);
    await new Promise<void>((resolve) => void watch.on(resolve));
    assert.deepEqual([watch.row("box/isl-1")["activity"], now() / 1000], ["missing", 30 + PACE.missingMs / 1000]);
  });
});
