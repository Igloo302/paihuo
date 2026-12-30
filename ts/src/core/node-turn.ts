/** A task of a batch on another machine, from its start to its end. See island-turn.ts for one in Vibe Island. */

import type { Clock } from "../os/clock.ts";
import { textOf } from "../os/loose.ts";
import { isLocalSid } from "../os/text.ts";
import type { FarTurn, TurnEnd } from "./elsewhere.ts";
import type { Told } from "./node-answers.ts";
import type { NodeSessions } from "./node-sessions.ts";
import type { Route } from "./nodes.ts";
import { NOT_FOUND } from "./session.ts";
import { MISSING, isTurnOver } from "./summary.ts";

/** One look at a session without a time limit. After it comes the next one. */
const WINDOW_MS = 120_000;

/** Asks the node again and again until the turn is over, or its time. */
export async function followOnNode(far: NodeSessions, clock: Clock, route: Route, { began, limit, ending, needs }: FarTurn): Promise<TurnEnd> {
  const last = limit === null ? Infinity : began + limit * 1000;
  const troubleOf = troubles(far, clock, route);
  while (!ending.aborted) {
    const now = clock.now();
    if (now >= last) return { how: "late" };
    for await (const told of far.turn(route, Math.min(WINDOW_MS, last - now), ending)) {
      const end = troubleOf(told);
      if (end !== null) return end;
      if (told.status !== 200) continue;
      const { said } = told;
      needs(said.get("attention"));
      if (isTurnOver(said.get("activity"))) return { how: "over", said, fetched: await far.conclusion(route, ending) };
    }
  }
  return { how: "ended" };
}

/** Looks at one answer after the other, and says when there has been trouble for too long. */
function troubles({ pace }: NodeSessions, clock: Clock, { name }: Route): (told: Told) => TurnEnd | null {
  /** Since when there is no good answer, and since when the node does not know the session. */
  let [since, lost]: [number | null, number | null] = [null, null];
  return ({ status, said, isFromNode, again }) => {
    const now = clock.now();
    if (status === 200) {
      [since, lost] = [null, null];
      return null;
    }
    if (status === 404 && said.get("error") === NOT_FOUND) {
      lost ??= now;
      const isMissing = isLocalSid(name) || now - lost >= pace.missingMs;
      return isMissing ? { how: "failed", why: NOT_FOUND, activity: MISSING } : null;
    }
    // A 5xx of the node itself may pass, such as the one for its Vibe Island.
    const mayPass = again || (isFromNode && status >= 500);
    since ??= now;
    if (mayPass && now - since < pace.patienceMs) return null;
    const why = textOf(said.get("error")) || (mayPass ? "no answer from node" : `HTTP ${status}`);
    return { how: "failed", why, stderr: textOf(said.get("stderr")) };
  };
}
