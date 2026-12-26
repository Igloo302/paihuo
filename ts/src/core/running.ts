/**
 * Which turns run here, and since when.
 *
 * None of it is in registry.json: an entry may say that a turn runs, but after a crash none does.
 */

import type { Clock } from "../os/clock.ts";

interface Turn {
  readonly number: number;
  /** By the clock; null after the end. */
  readonly began: number | null;
  /** Milliseconds, if its clock has stopped before its end. */
  readonly took?: number;
}

export class Running {
  readonly #clock: Clock;
  readonly #turns = new Map<string, Turn>();
  /** The sessions that are about to have a next turn, and since when. */
  readonly #prepared = new Map<string, { readonly since: number }>();

  constructor(clock: Clock) {
    this.#clock = clock;
  }

  /** Of the latest turn; 0 if there is none. */
  number(sid: string): number {
    return this.#turns.get(sid)?.number ?? 0;
  }

  /** The milliseconds since the running turn has begun; null if none runs. */
  spent(sid: string): number | null {
    const { began = null, took = null } = this.#turns.get(sid) ?? {};
    const since = this.#prepared.get(sid)?.since ?? began;
    return since === null ? null : (took ?? this.#clock.now() - since);
  }

  stopClock(sid: string): number | null {
    const [turn, took] = [this.#turns.get(sid), this.spent(sid)];
    if (turn !== undefined && took !== null) this.#turns.set(sid, { ...turn, took });
    return took;
  }

  begin(sid: string): void {
    this.#prepared.delete(sid);
    this.#turns.set(sid, { number: this.number(sid) + 1, began: this.#clock.now() });
  }

  end(sid: string): void {
    this.#turns.set(sid, { number: this.number(sid), began: null });
  }

  /** Returns a function that calls it off: false if the turn has begun, or if it is about another one by now. */
  prepare(sid: string): () => boolean {
    const mine = { since: this.#clock.now() };
    this.#prepared.set(sid, mine);
    return () => this.#prepared.get(sid) === mine && this.#prepared.delete(sid);
  }

  isPreparing(sid: string): boolean {
    return this.#prepared.has(sid);
  }

  forget(sid: string): void {
    this.#prepared.delete(sid);
    this.#turns.delete(sid);
  }
}
