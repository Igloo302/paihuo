/** The rows of sessions on nodes, in an answer that has conclusions too. */

import type { JsonValue } from "../os/json.ts";
import type { Caller } from "./answer.ts";
import { wordsIn } from "./node-answers.ts";
import type { NodeSessions } from "./node-sessions.ts";
import { OVER } from "./node-waits.ts";
import type { Route } from "./nodes.ts";
import { statusOf } from "./summary.ts";
import type { WaitRow } from "./summary.ts";

/** As long as nobody has asked for its conclusion. */
export function farRow({ sid, activity = null, duration_sec, process_exit_code, attention, error, stderr }: WaitRow, target: JsonValue | undefined): WaitRow {
  return { sid, activity, duration_sec, process_exit_code, target, attention, error, stderr, result: "", status: statusOf(activity, "", wordsIn(error)) };
}

/** The rows with the conclusions of the turns that are over on nodes: those are still there. */
export async function concluded(far: NodeSessions, caller: Caller, rows: readonly WaitRow[], away: ReadonlyMap<string, Route>): Promise<readonly WaitRow[]> {
  const over = rows.filter(({ sid, activity }) => away.has(String(sid)) && OVER.includes(activity));
  const fetched = await far.conclusions(caller, over.flatMap(({ sid }) => away.get(String(sid)) ?? []));
  const found = new Map(over.map(({ sid }, n) => [sid, fetched[n]]));
  return rows.map((row) => {
    const { result = "", error = row["error"], stderr = row["stderr"] } = found.get(row["sid"]) ?? {};
    return found.has(row["sid"]) ? { ...row, error, stderr: stderr || undefined, result, status: statusOf(row["activity"] ?? null, result, wordsIn(error)) } : row;
  });
}
