/** Waiting for a person during an ACP turn (Section 9.1). */

import type { JsonObject } from "../os/json.ts";
import { isOfPlugin } from "./acp-jobs.ts";
import type { Job } from "./acp-jobs.ts";
import type { TurnEnd } from "./acp-turn.ts";
import type { Store } from "./store.ts";
import { ACTIVITY, WaitingTracker, messageOfEntry, timeoutResult } from "./waiting-approval.ts";

export class SessionWaiting {
  readonly #tracker = new WaitingTracker();
  #turn: number | null = null;

  /** Binds to the turn that is running; drops late tool updates after it ends. */
  bind(turn: number): void {
    this.#turn = turn;
    this.#tracker.reset();
  }

  reset(): void {
    this.#turn = null;
    this.#tracker.reset();
  }

  hear(update: JsonObject, job: Job, store: Store, sid: string): void {
    const turn = this.#turn;
    if (turn === null || store.turnOf(sid) !== turn) return;
    const enabled = isOfPlugin(job.target) && job.target.approval;
    const fields = this.#tracker.hear(update, enabled);
    if (fields === null) return;
    const why = fields["activity"] === ACTIVITY ? "waiting" : "progress";
    store.change(sid, why, fields, turn);
    if (why === "progress" && fields["activity"] === "processing") void store.recordWithout(sid, "progress", ["waiting"]);
  }
}

export function endIfWaiting(store: Store, sid: string, end: TurnEnd): TurnEnd {
  if (end.fields["activity"] !== "failed" || store.get(sid)?.get("activity") !== ACTIVITY) return end;
  const result = String(end.fields["result"] ?? "");
  if (!/timeout/i.test(result)) return end;
  return { ...end, fields: { ...end.fields, result: timeoutResult(messageOfEntry(store.get(sid))) } };
}