/** The lists of all targets and sessions: what paihuo has itself, and what Vibe Island has. */

import type { Answer } from "./answer.ts";
import type { Island } from "./island.ts";
import { TARGETS, sessionsQuestion } from "./island-words.ts";
import { rowsOfPlugins, statesOf } from "./plugins.ts";
import type { Plugins } from "./plugins.ts";
import { newestFirst, rowsOf } from "./session.ts";
import type { Row } from "./session.ts";
import type { Store } from "./store.ts";
import type { Targets } from "./targets.ts";
import { onceSaved } from "./wait.ts";

export interface TargetParts {
  readonly targets: Targets;
  readonly plugins: Plugins;
  readonly island: Island;
}

export async function listTargets({ targets, plugins, island }: TargetParts): Promise<Answer> {
  const listed = await plugins.prepare();
  const { status, body } = await island.list(TARGETS, async (rows) => {
    return { targets: [...rows, ...(await targets.rows()), ...rowsOfPlugins(listed)] };
  });
  return { status, body: listed.length === 0 || status !== 200 ? body : { ...body, plugins: statesOf(listed) } };
}

/** The newest ones first. Of two with the same sid, that of Vibe Island is there. */
export function listSessions(store: Store, island: Island, isWanted: (row: Row) => boolean = () => true): Promise<Answer> {
  const begun = () => new Map(store.sids().map((sid) => [sid, store.get(sid)?.get("target") ?? null]));
  return onceSaved(store, island.list(sessionsQuestion(begun), async (rows) => {
    const known = new Set(rows.map(({ sid }) => sid));
    const ours = rowsOf(store).filter(({ sid }) => !known.has(sid));
    return { sessions: newestFirst([...rows, ...ours]).filter(isWanted) };
  }));
}
