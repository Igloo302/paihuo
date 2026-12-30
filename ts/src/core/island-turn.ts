/** A task of a batch in Vibe Island, from its start to its end. */

import { pause, unlessEnded } from "../os/clock.ts";
import { isTruthy } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { FETCH_MS, fetchConclusion } from "./elsewhere.ts";
import type { Fetched } from "./elsewhere.ts";
import { IslandWatch, LOOK_MS } from "./island-watch.ts";
import type { WatchParts } from "./island-watch.ts";
import { MISSING, isTurnOver } from "./summary.ts";

/** So long it may give no good answer. Then the task has failed, whatever becomes of its session. */
const TROUBLE_MS = 30_000;

export interface Followed {
  readonly sid: string;
  /** Milliseconds for the task. Null if it has no limit. */
  readonly limit: number | null;
  /** When paihuo ends, or the batch. */
  readonly ending: AbortSignal;
  /** Told of each look: what the session needs from the user, or nothing. */
  readonly needs: (attention: JsonValue | undefined) => void;
}

/** How it has ended. */
export type TurnEnd =
  | { readonly how: "over"; readonly fields: Readonly<Record<"activity" | "duration_sec" | "process_exit_code", JsonValue>>; readonly fetched: Fetched }
  | { readonly how: "late" | "ended" | "missing" }
  | { readonly how: "trouble"; readonly why: string; readonly stderr: string };

/** Looks again and again until it is over. When its time is up, it looks once more before that counts. */
export async function followTurn(parts: WatchParts, { sid, limit, ending, needs }: Followed): Promise<TurnEnd> {
  const { island, clock } = parts;
  const [end, watch] = [clock.now() + (limit ?? Infinity), new IslandWatch(parts, [sid])];
  /** Since when there is trouble. */
  let since: number | null = null;
  for (;;) {
    const trouble = ending.aborted ? undefined : await unlessEnded([ending], watch.look());
    if (trouble === undefined) return { how: "ended" };
    const now = clock.now();
    since = trouble === null ? null : (since ?? now);
    if (trouble !== null && now - (since ?? now) >= TROUBLE_MS) {
      const stderr = String(trouble.body["stderr"] ?? "");
      return { how: "trouble", why: trouble.status === 504 ? "island timeout" : stderr || "island", stderr };
    }
    // If there is trouble, they are still as in the last good answer, and then it was not over.
    const [row, activity] = [watch.rowOf(sid), watch.activityOf(sid)];
    if (activity === MISSING) return { how: "missing" };
    if (row !== null) {
      const attention = row.get("attention");
      needs(isTruthy(attention) ? attention : undefined);
      if (isTurnOver(activity)) {
        const fields = { activity, duration_sec: row.get("duration_sec") ?? null, process_exit_code: row.get("process_exit_code") ?? null };
        return { how: "over", fields, fetched: await fetchConclusion(() => island.conclusion(sid), clock, now + FETCH_MS, [ending]) };
      }
    }
    if (now >= end) return { how: "late" };
    await pause(clock, Math.min(LOOK_MS, end - now), [ending]);
  }
}
