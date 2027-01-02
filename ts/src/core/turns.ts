/**
 * The turns that run here, of a kind of agent that begins and ends with each of them.
 *
 * A turn has its place from the moment somebody asks for it. It gives the place back as soon as its
 * end is in the Store: who is told that it is over must find room for the next one.
 */

import { within } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import type { Agent } from "../os/process.ts";
import type { Answer } from "./answer.ts";
import { Places, endAllIn } from "./places.ts";
import type { Line } from "./places.ts";

/** So long somebody who stops a turn waits for what comes before and after the end of its agent. */
export const STOP_MS = 3000;

export type Taken =
  | { readonly turn: Turn; readonly refusal: null }
  | { readonly turn: null; readonly refusal: Answer };

export class Turns {
  readonly #clock: Clock;
  readonly #places: Places<Turn>;

  constructor(kind: string, most: number, clock: Clock) {
    this.#clock = clock;
    this.#places = new Places({ kind, most, clock });
  }

  /** Whether paihuo is stopping and takes no more turns. */
  get isClosed(): boolean {
    return this.#places.isClosed;
  }

  get(sid: string): Turn | undefined {
    return this.#places.get(sid);
  }

  /** A place for the next turn of a session, or why there is none. With `line`, a new one waits for it. */
  async take(sid: string, line: Line | null = null): Promise<Taken> {
    const turn = new Turn(sid, this.#clock);
    const refusal = await this.#places.take(turn, { line });
    return refusal === null ? { turn, refusal } : { turn: null, refusal };
  }

  /** The next one may begin now. Call it together with the change that ends this turn. */
  free(turn: Turn): void {
    this.#places.free(turn);
  }

  /** Ends all of them side by side, and gives nobody a place any more. */
  async endAll(reason: string): Promise<void> {
    await endAllIn(this.#places, reason);
  }
}

export class Turn {
  readonly sid: string;
  readonly #clock: Clock;
  readonly #begun = Promise.withResolvers<void>();
  readonly #over = Promise.withResolvers<void>();
  #agent: Agent | null = null;
  #stopped: string | null = null;
  /** After a stop has waited its fill with no agent, a spawn may still finish and must be ended. */
  #spawnMayCome = false;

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
    if (this.#spawnMayCome) void agent.end();
  }

  /** All about it is over: its end is on the disk, or the disk does not take it, or it was never recorded. */
  finish(): void {
    this.#over.resolve();
  }

  /** Ends its agent, and waits until its end is recorded. If it has no agent yet, it gets none. */
  async stop(reason: string): Promise<void> {
    this.#stopped = reason;
    await within(this.#clock, STOP_MS, Promise.race([this.#begun.promise, this.#over.promise]));
    if (this.#agent === null) this.#spawnMayCome = true;
    else await this.#agent.end();
    await within(this.#clock, STOP_MS, this.#over.promise);
  }
}
