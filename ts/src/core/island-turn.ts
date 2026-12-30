/** A task of a batch in Vibe Island, from its start to its end. See node-turn.ts for one on another machine. */

import { sleep, unlessEnded } from "../os/clock.ts";
import { textOf } from "../os/loose.ts";
import { PATIENCE_MS } from "./elsewhere.ts";
import type { FarTurn, TurnEnd } from "./elsewhere.ts";
import { IslandWatch, LOOK_MS } from "./island-watch.ts";
import type { WatchParts } from "./island-watch.ts";
import { NOT_FOUND } from "./session.ts";
import { MISSING, isTurnOver } from "./summary.ts";

/** Looks again and again until it is over. When its time is up, it looks once more before that counts. */
export async function followInIsland(parts: WatchParts, sid: string, { began, limit, ending, needs }: FarTurn): Promise<TurnEnd> {
  const { island, clock } = parts;
  const [end, watch] = [limit === null ? Infinity : began + limit * 1000, new IslandWatch(parts, [sid])];
  /** Since when there is trouble. */
  let since: number | null = null;
  for (;;) {
    const trouble = ending.aborted ? undefined : await unlessEnded([ending], watch.look());
    if (trouble === undefined) return { how: "ended" };
    const now = clock.now();
    since = trouble === null ? null : (since ?? now);
    if (trouble !== null && now - (since ?? now) >= PATIENCE_MS) {
      const stderr = textOf(trouble.body["stderr"] as string | undefined);
      return { how: "failed", why: trouble.status === 504 ? "island timeout" : stderr || "island", stderr };
    }
    // If there is trouble, they are still as in the last good answer, and then it was not over.
    const [row, activity] = [watch.rowOf(sid), watch.activityOf(sid)];
    if (activity === MISSING) return { how: "failed", why: NOT_FOUND, activity };
    if (row !== null) {
      needs(row.get("attention"));
      if (isTurnOver(activity)) return { how: "over", said: row, fetched: await island.fetched(sid, [ending]) };
    }
    if (now >= end) return { how: "late" };
    await sleep(clock, Math.min(LOOK_MS, end - now), ending);
  }
}
