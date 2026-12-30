/** The task of a batch whose session is on another machine: from its start to its end, or to that of its time. */

import { spentSeconds } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { Float } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { firstCharacters, isLocalSid, oneLine } from "../os/text.ts";
import { WORDS_MAX } from "./answer.ts";
import { wordsIn } from "./node-answers.ts";
import type { Told } from "./node-answers.ts";
import type { NodeSessions } from "./node-sessions.ts";
import { MISSING, NOT_FOUND, OVER } from "./node-waits.ts";
import type { Route } from "./nodes.ts";
import { detailsOf } from "./session.ts";
import { conclusionIn, statusOf } from "./summary.ts";
import type { WaitRow } from "./summary.ts";

/** One look at a session without a time limit. After it comes the next one. */
const WINDOW_MS = 120_000;

export interface FarTurn {
  readonly route: Route;
  /** By the clock. */
  readonly began: number;
  /** Seconds; null for none. */
  readonly limit: number | null;
}

/** The last row of a task, without what the batch itself knows. */
export type FarEnd = WaitRow & {
  /** The turn is over, but its conclusion did not come: somebody may ask for it once more. */
  readonly isUnclear?: boolean;
};

export class FarFollower {
  readonly #far: NodeSessions;
  readonly #clock: Clock;
  readonly #turn: FarTurn;
  /** Since when there is no good answer, and since when the node does not know the session. */
  #trouble: number | null = null;
  #lost: number | null = null;
  /** What the turn needs from the user meanwhile. */
  attention: JsonValue | undefined = undefined;
  /** Whether another turn may have begun in the session after that of the task. */
  isLater = (): boolean => false;

  constructor(far: NodeSessions, clock: Clock, turn: FarTurn) {
    this.#far = far;
    this.#clock = clock;
    this.#turn = turn;
  }

  /** The row when the task is over. Null if `signal` is aborted before: then only the batch knows why. */
  async end(signal: AbortSignal): Promise<FarEnd | null> {
    const { began, limit, route } = this.#turn;
    const last = limit === null ? Infinity : began + limit * 1000;
    while (!signal.aborted) {
      const now = this.#clock.now();
      if (now >= last) return this.#stopped(signal);
      for await (const told of this.#far.turn(route, Math.min(WINDOW_MS, last - now), signal)) {
        const end = this.#look(told);
        if (end === "over") return this.#over(told, signal);
        if (end !== null) return end;
      }
    }
    return null;
  }

  /** What an answer means: "over", why the task has failed, or null if it goes on. */
  #look({ status, said, isFromNode, again }: Told): FarEnd | "over" | null {
    const now = this.#clock.now();
    if (status === 200) {
      [this.#trouble, this.#lost] = [null, null];
      this.attention = detailsOf(said).attention;
      return OVER.includes(said.get("activity")) ? "over" : null;
    }
    if (status === 404 && said.get("error") === NOT_FOUND) {
      this.#lost ??= now;
      // Vibe Island may not list a session at once that has just begun.
      const isMissing = isLocalSid(this.#turn.route.name) || now - this.#lost >= this.#far.pace.missingMs;
      return isMissing ? this.#failed(NOT_FOUND, "", MISSING) : null;
    }
    // A 5xx of the node itself may pass, such as the one for its Vibe Island.
    const mayPass = again || (isFromNode && status >= 500);
    this.#trouble ??= now;
    if (mayPass && now - this.#trouble < this.#far.pace.patienceMs) return null;
    return this.#failed(wordsIn(said.get("error")) || (mayPass ? "no answer from node" : `HTTP ${status}`), wordsIn(said.get("stderr")));
  }

  #failed(reason: string, stderr = "", activity = "failed"): FarEnd {
    const error = oneLine(reason) || "failed";
    const spent = new Float(spentSeconds(this.#clock.now() - this.#turn.began));
    return { activity, status: "failed", result: conclusionIn(`FAIL ${error}`), duration_sec: spent, error, stderr: firstCharacters(stderr, WORDS_MAX) || undefined };
  }

  async #over({ said }: Told, signal: AbortSignal): Promise<FarEnd> {
    this.isLater = this.#far.messages.since(this.#turn.route);
    const { result, error, stderr } = await this.#far.conclusion(this.#turn.route, signal);
    const [activity, isUnclear] = [said.get("activity") ?? null, error !== undefined];
    return { ...detailsOf(said), activity, status: statusOf(activity, result, error ?? ""), result, error, stderr: stderr || undefined, isUnclear };
  }

  /** Its time is up. As long as the node has not stopped it, it still runs. */
  async #stopped(signal: AbortSignal): Promise<FarEnd> {
    await this.#far.stop(this.#turn.route, signal);
    return { ...this.#failed(`task timeout after ${this.#turn.limit}s`), status: "timed_out" };
  }
}
