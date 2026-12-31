/** The lists of all targets and sessions: what paihuo has itself, and what Vibe Island and other machines have. */

import type { JsonObject } from "../os/json.ts";
import type { Answer, Caller } from "./answer.ts";
import type { Opened, Tools } from "./core-parts.ts";
import { TARGETS, sessionsQuestion } from "./island-words.ts";
import { rowsOfPlugins, statesOf } from "./plugins.ts";
import { needsSomething, newestFirst, rowsOf } from "./session.ts";
import { onceSaved } from "./until-over.ts";

type Parts = Pick<Tools, "targets" | "plugins" | "island"> & Pick<Opened, "store" | "far">;
type List = "targets" | "sessions" | "pending";

export function listTargets({ targets, plugins, island, far }: Parts, caller: Caller): Promise<Answer> {
  return withNodes(far, caller, "targets", async (others) => {
    const listed = await plugins.prepare();
    const { status, body } = await island.list(TARGETS, async (rows) => {
      const own = [...(await targets.rows()), ...rowsOfPlugins(listed)];
      const sorted = [...own.filter((row) => row["tier"] === "standard"), ...own.filter((row) => row["tier"] !== "standard")];
      return { targets: [...rows, ...sorted, ...(await others)] };
    });
    return { status, body: listed.length === 0 || status !== 200 ? body : { ...body, plugins: statesOf(listed) } };
  });
}

/**
 * The newest ones first, and those of nodes after them. Of two with the same sid, that of Vibe
 * Island is there. `pending` has only those that need something from the user.
 */
export function listSessions({ store, island, far }: Parts, caller: Caller, what: "sessions" | "pending"): Promise<Answer> {
  const begun = () => new Map(store.sids().map((sid) => [sid, store.get(sid)?.get("target") ?? null]));
  return withNodes(far, caller, what, (others) => onceSaved(store, island.list(sessionsQuestion(begun), async (rows) => {
    const theirs = await others; // Ours come after that: they should be of the moment of the answer.
    const known = new Set(rows.map(({ sid }) => sid));
    const own = newestFirst([...rows, ...rowsOf(store).filter(({ sid }) => !known.has(sid))]);
    return { sessions: [...own.filter(({ attention }) => what === "sessions" || needsSomething(attention)), ...theirs] };
  })));
}

/** Nodes are asked at once, so `own` has to wait for their rows only when it has nothing else to do. */
async function withNodes(far: Parts["far"], caller: Caller, what: List, own: (others: Promise<readonly JsonObject[]>) => Promise<Answer>): Promise<Answer> {
  const asked = far.list(caller, what);
  const others = asked.then((list) => list?.rows ?? []);
  others.catch(() => undefined); // The caller may leave before anybody has asked for them. That is told here.
  const [{ status, body }, found] = await Promise.all([own(others), asked]);
  return { status, body: found === null || status !== 200 ? body : { ...body, nodes: found.states } };
}
