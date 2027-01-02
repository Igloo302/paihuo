/** Waiting for a person during an ACP turn (Section 9.1). */

import type { JsonObject } from "../os/json.ts";
import { isOfPlugin } from "./acp-jobs.ts";
import type { Job } from "./acp-jobs.ts";
import type { TurnEnd } from "./acp-turn.ts";
import type { Store } from "./store.ts";
import { ACTIVITY, WaitingTracker, messageOfEntry, timeoutResult } from "./waiting-approval.ts";

export class SessionWaiting {
  readonly #tracker = new WaitingTracker();

  reset(): void {
    this.#tracker.reset();
  }

  hear(update: JsonObject, job: Job, store: Store, sid: string): void {
    const enabled = isOfPlugin(job.target) && job.target.approval;
    const fields = this.#tracker.hear(update, enabled);
    if (fields === null) return;
    const why = fields["activity"] === ACTIVITY ? "waiting" : "progress";
    const number = store.turnOf(sid);
    store.change(sid, why, fields, number);
    if (why === "progress" && fields["activity"] === "processing") void store.recordWithout(sid, "progress", ["waiting"]);
  }
}

export function endIfWaiting(store: Store, sid: string, end: TurnEnd): TurnEnd {
  if (end.fields["activity"] !== "failed" || store.get(sid)?.get("activity") !== ACTIVITY) return end;
  return { ...end, fields: { ...end.fields, result: timeoutResult(messageOfEntry(store.get(sid))) } };
}