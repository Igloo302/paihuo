/** How a cli turn runs its command: stops must win over a spawn that finishes late. */

import assert from "node:assert/strict";
import * as fs from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

import type { AgentCommand, Started } from "../src/os/process.ts";
import { runner, shell } from "./cli-help.ts";
import { until } from "./help.ts";

const GOES_ON = "n=0; while [ $n -lt 600 ]; do sleep 0.1; n=$((n+1)); done";

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

test("a stop that returns before spawn settles does not leave the process group behind", async (t) => {
  const place = await runner(t, [shell("hangs", `echo $$ > ../pid; ${GOES_ON}`, { timeout: 600 })], { most: 1 });
  const { agents } = place.parts;
  const gate = Promise.withResolvers<void>();
  const realStart = agents.start.bind(agents);
  agents.start = async (command: AgentCommand): Promise<Started> => {
    const started = await realStart(command);
    if (started.agent !== null) await gate.promise;
    return started;
  };
  const sid = await place.start("hangs");
  const pid = (): number => (fs.existsSync(join(place.folder, "pid")) ? Number(fs.readFileSync(join(place.folder, "pid"), "utf8")) : 0);
  await until("it runs", () => pid() > 1);
  const stopped = place.cli.stop(sid);
  await stopped;
  gate.resolve();
  await place.over(sid);
  await until("no process group remains", () => !alive(pid()));
  assert.deepEqual(place.field(sid, "result"), "FAIL stopped");
  assert.notEqual(place.field(sid, "duration_sec"), null);
  assert.notEqual(place.field(sid, "process_exit_code"), null);
});