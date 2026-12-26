/** Settles the sessions whose process or turn went away with the previous paihuo. */

import type { Clock } from "../os/clock.ts";
import { isJsonList, isJsonObject, isTruthy } from "../os/json.ts";
import type { JsonObject } from "../os/json.ts";
import { conclusionOf } from "./conclusion.ts";
import { withFields } from "./frozen.ts";
import type { Entry, Fields } from "./frozen.ts";
import type { Logs } from "./logs.ts";
import { isKind, kindOf } from "./session.ts";
import type { Store } from "./store.ts";

const RESTARTED = "FAIL paihuo restarted";

/**
 * Afterwards a turn that was cut off has failed, a session whose agent is gone is over, and each
 * has its conclusion in its entry. So no row in a list needs a log.
 */
export async function settleSessions(
  store: Store,
  logs: Logs,
  clock: Clock,
  say: (line: string) => void,
): Promise<void> {
  for (const [sid, entry] of store.entries()) {
    if (kindOf(entry) === null) continue;
    const ended = await endedFields(sid, entry, logs, clock);
    // Cut off just now, or left by a version that did not settle it.
    const settled = isTruthy(entry.get("settled"))
      ? {}
      : { result: await conclusionOf(sid, withFields(entry, ended), logs, say), settled: true };
    const news = Object.entries({ ...ended, ...settled }).filter(([name, value]) => entry.get(name) !== value);
    if (news.length > 0) store.change(sid, "result" in ended ? "end" : "expire", Object.fromEntries(news));
  }
}

async function endedFields(sid: string, entry: Entry, logs: Logs, clock: Clock): Promise<Fields> {
  if (isTruthy(entry.get("expired"))) return {};
  // A conversation with a remote agent has no process here to lose.
  const expired = !isKind(entry, "a2a");
  if (entry.get("activity") === "processing") {
    const inbound = await inboundCutOff(sid, entry, logs, clock);
    return { expired, activity: "failed", result: RESTARTED, ...(inbound === null ? {} : { inbound }) };
  }
  return expired && entry.get("activity") !== "failed" ? { expired, activity: "done" } : { expired };
}

/** For a session that an A2A client has begun: its list of turns, with the end of the last one. */
async function inboundCutOff(sid: string, entry: Entry, logs: Logs, clock: Clock): Promise<JsonObject | null> {
  const inbound = entry.get("inbound");
  const turns = isJsonObject(inbound) ? inbound.get("turns") : undefined;
  const last = isJsonList(turns) ? turns.at(-1) : undefined;
  if (!isJsonObject(inbound) || !isJsonList(turns)) return null;
  if (!isJsonObject(last) || last.get("state") !== "working") return null;
  const turn = {
    state: "failed",
    result: RESTARTED,
    changed: new Date(clock.date()).toISOString(),
    size: await logs.size(sid),
    extract: entry.get("extract") ?? null,
  };
  return withFields(inbound, { turns: [...turns.slice(0, -1), new Map(Object.entries(turn))] });
}
