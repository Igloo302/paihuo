/** Settles the sessions whose process or turn went away with the previous paihuo. */

import type { Clock } from "../os/clock.ts";
import { isTruthy } from "../os/json.ts";
import { conclusionOf } from "./conclusion.ts";
import { withFields } from "./frozen.ts";
import type { Entry, Fields } from "./frozen.ts";
import { withInbound } from "./inbound.ts";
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
    return withInbound(sid, entry, { expired, activity: "failed", result: RESTARTED }, logs, clock);
  }
  return expired && entry.get("activity") !== "failed" ? { expired, activity: "done" } : { expired };
}
