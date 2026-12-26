/**
 * The turns that run here, of one kind of agent: so many at a time, and one for each session.
 *
 * A turn has its place from the moment somebody asks for it. It gives the place back as soon as its
 * end is in the Store: who is told that it is over must find room for the next one.
 */

import { within } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import type { Agent } from "../os/process.ts";
import { refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";

/** So long somebody who stops a turn waits for what comes before and after the end of its agent. */
export const STOP_MS = 3000;

export type Taken =
  | { readonly turn: Turn; readonly refusal: null }
  | { readonly turn: null; readonly refusal: Answer };

export class Turns {
  readonly #kind: string;
  readonly #most: number;
  readonly #clock: Clock;
  readonly #live = new Map<string, Turn>();
  #isStopping = false;

  constructor(kind: string, most: number, clock: Clock) {
    this.#kind = kind;
    this.#most = most;
    this.#clock = clock;
  }

  get(sid: string): Turn | undefined {
    return this.#live.get(sid);
  }

  /** A place for the next turn of a session, or why there is none. */
  take(sid: string): Taken {
    const no = (status: number, error: string): Taken => ({ turn: null, refusal: refusal(status, error) });
    if (this.#live.has(sid)) return no(409, `${this.#kind} turn in progress`);
    if (this.#isStopping) return no(503, "paihuo is stopping");
    if (this.#live.size >= this.#most) return no(429, `${this.#kind} concurrency limit`);
    const turn = new Turn(sid, this.#clock);
    this.#live.set(sid, turn);
    return { turn, refusal: null };
  }

  /** The next one may begin now. Call it together with the change that ends this turn. */
  free(turn: Turn): void {
    if (this.#live.get(turn.sid) === turn) this.#live.delete(turn.sid);
  }

  /** Ends all of them side by side, and gives nobody a place any more. */
  async endAll(reason: string): Promise<void> {
    this.#isStopping = true;
    await Promise.all([...this.#live.values()].map((turn) => turn.stop(reason)));
  }
}

export class Turn {
  readonly sid: string;
  readonly #clock: Clock;
  readonly #begun = Promise.withResolvers<void>();
  readonly #over = Promise.withResolvers<void>();
  #agent: Agent | null = null;
  #stopped: string | null = null;

  constructor(sid: string, clock: Clock) {
    this.sid = sid;
    this.#clock = clock;
  }

  /** Why somebody has stopped it: "" if that was asked for. Null if nobody has. */
  get stopped(): string | null {
    return this.#stopped;
  }

  /** Its agent runs now. Whoever starts one has to look at `stopped` just before that. */
  begin(agent: Agent): void {
    this.#agent = agent;
    this.#begun.resolve();
  }

  /** All about it is over: its end is on the disk, or the disk does not take it, or it was never recorded. */
  finish(): void {
    this.#over.resolve();
  }

  /** Ends its agent, and waits until its end is recorded. If it has no agent yet, it gets none. */
  async stop(reason: string): Promise<void> {
    this.#stopped = reason;
    await within(this.#clock, STOP_MS, Promise.race([this.#begun.promise, this.#over.promise]));
    await this.#agent?.end();
    await within(this.#clock, STOP_MS, this.#over.promise);
  }
}
