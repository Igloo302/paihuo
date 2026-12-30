/**
 * What sessions of Vibe Island do, for those who wait for them.
 *
 * It tells nobody of a change, so it is asked again and again as long as somebody waits.
 */

import type { Clock } from "../os/clock.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import type { Answer } from "./answer.ts";
import type { Island } from "./island.ts";
import { rowWith } from "./island-words.ts";
import { MISSING } from "./summary.ts";
import type { Asked } from "./wait.ts";

/** From the end of one look to the next. */
export const LOOK_MS = 3000;
/** So long a session may be missing in its list: one that has just begun may not be there yet. */
const MISSING_MS = 15_000;

export interface WatchParts {
  readonly island: Island;
  readonly clock: Clock;
}

/** Looks at some sessions, known by their sids or by how these begin. */
export class IslandWatch {
  readonly #parts: WatchParts;
  readonly #began: number;
  /** When each of them was last in the list. */
  readonly #seen: Map<string, number>;
  /** When the last look has ended; null before the first one. */
  #looked: number | null = null;
  #rows: readonly JsonValue[] = [];

  constructor(parts: WatchParts, sids: readonly string[]) {
    this.#parts = parts;
    this.#began = parts.clock.now();
    this.#seen = new Map(sids.map((sid) => [sid, this.#began]));
  }

  /** From now on it looks at this one, too. */
  add(sid: string): void {
    this.#seen.set(sid, this.#parts.clock.now());
  }

  /** When to look again. */
  get next(): number {
    return this.#looked === null ? -Infinity : this.#looked + LOOK_MS;
  }

  /** Null if Vibe Island has answered, else what is wrong. */
  async look(): Promise<Answer | null> {
    const { island, clock } = this.#parts;
    const told = await island.sessions(this.#began);
    const [now, before] = [clock.now(), this.#looked ?? this.#began];
    this.#looked = now;
    if (!("status" in told)) this.#rows = told;
    for (const [sid, seen] of this.#seen) {
      // Without an answer it does not say that a session is gone.
      if ("status" in told) this.#seen.set(sid, seen + now - before);
      else if (this.rowOf(sid) !== null) this.#seen.set(sid, now);
    }
    return "status" in told ? told : null;
  }

  /** As Vibe Island has it. Null if it is not in the list. */
  rowOf(sid: string): JsonObject | null {
    return rowWith(this.#rows, sid);
  }

  /** What it is doing; null as long as nobody knows. */
  activityOf(sid: string): JsonValue {
    const row = this.rowOf(sid);
    if (row !== null) return row.get("activity") ?? null;
    return (this.#looked ?? this.#began) - (this.#seen.get(sid) ?? this.#began) >= MISSING_MS ? MISSING : null;
  }
}

/** For a wait that ends with the first trouble. When its time is up, it looks once more. */
export function askedByOne(watch: IslandWatch): Asked {
  return { next: (end) => Math.min(watch.next, end), ask: () => watch.look() };
}
