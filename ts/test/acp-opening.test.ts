/** Starting an ACP agent or plugin: a stop during spawn must not leave a process behind. */

import { existsSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { test } from "node:test";

import type { AgentCommand } from "../src/os/process.ts";
import { HANGS, acpRunner } from "./acp-help.ts";
import { until } from "./help.ts";

const task = (name: string): { readonly kind: "acp"; readonly name: string; readonly text: string; readonly run: null; readonly folder: null; readonly model: null; readonly effort: null } =>
  ({ kind: "acp", name, text: "x", run: null, folder: null, model: null, effort: null });

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
}

test("a stop that returns before spawn settles does not leave the acp process behind", async (t) => {
  const place = await acpRunner(t, { hangs: `echo $$ > ../pid; ${HANGS}` });
  const { agents, places } = place.parts;
  const gate = Promise.withResolvers<void>();
  const realStart = agents.start.bind(agents);
  agents.start = async (command: AgentCommand) => {
    const started = await realStart(command);
    if (started.agent !== null) await gate.promise;
    return started;
  };
  const pid = (): number => (existsSync(join(place.folder, "pid")) ? Number(readFileSync(join(place.folder, "pid"), "utf8")) : 0);
  place.acp.start(task("hangs"));
  await until("session has a place", () => places.all().length > 0);
  const sid = places.all()[0]!.sid;
  await until("it runs", () => pid() > 1);
  const stopped = place.acp.stop(sid);
  await stopped;
  gate.resolve();
  await until("no process remains", () => !alive(pid()));
  await until("session gone", () => !place.acp.runs(sid));
});