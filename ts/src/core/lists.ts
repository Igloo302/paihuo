/** The lists: what is on this machine, and after it what the paihuo on others have. */

import type { JsonObject } from "../os/json.ts";
import type { Answer, Caller } from "./answer.ts";
import type { Opened, Tools } from "./core-parts.ts";
import { listOf } from "./island.ts";
import { rowsOfPlugins, statesOf } from "./plugins.ts";
import { needsSomething, rowsOf } from "./session.ts";
import type { Row } from "./session.ts";
import { onceSaved } from "./wait.ts";

export function listTargets({ targets, plugins }: Tools, opened: Opened, caller: Caller): Promise<Answer> {
  return withNodes(opened, caller, "targets", async (far) => {
    const [rows, listed, others] = await Promise.all([targets.rows(), plugins.prepare(), far]);
    const { status, body } = listOf({ folders: [], targets: [...rows, ...rowsOfPlugins(listed), ...others] });
    return { status, body: listed.length === 0 ? body : { ...body, plugins: statesOf(listed) } };
  });
}

/** `pending` has only those that need something from the user. */
export function listSessions(opened: Opened, caller: Caller, what: "sessions" | "pending"): Promise<Answer> {
  const { store } = opened;
  return withNodes(opened, caller, what, async (far) => {
    const others = await far; // Ours come after that: they should be of the moment of the answer.
    const own = rowsOf(store).filter((row) => what === "sessions" || needsSomething(row["attention"]));
    return onceSaved(store, listOf({ sessions: [...own, ...others] }));
  });
}

/** Nodes are asked at once, so `own` has to wait for their rows only when it has nothing else to do. */
async function withNodes(
  { far }: Opened,
  caller: Caller,
  what: "targets" | "sessions" | "pending",
  own: (far: Promise<readonly (Row | JsonObject)[]>) => Promise<Answer>,
): Promise<Answer> {
  const asked = far.list(caller, what);
  const [{ status, body }, found] = await Promise.all([own(asked.then((list) => list?.rows ?? [])), asked]);
  return { status, body: found === null || status !== 200 ? body : { ...body, nodes: found.states } };
}
