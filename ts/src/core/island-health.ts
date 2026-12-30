/**
 * Whether Vibe Island can be used, for /health.
 *
 * Anybody may ask for that again and again, without a key. So not everybody starts a command: one
 * of them does, and the others get the last answer, or wait for the new one if that is too old.
 */

import type { Clock } from "../os/clock.ts";
import { Queue } from "../os/queue.ts";
import type { IslandCommand } from "./island-program.ts";
import { targetRows } from "./island-words.ts";

/** So long it may take. */
const LIMIT_SEC = 5;
/** An answer is renewed after the first time, and not given any more after the second. */
const KEPT_MS = 30_000;
const OLD_MS = 60_000;
/** An app that was closed may be opened at any moment, and to look at that is quick. */
const LOOK_MS = 2000;

export interface IslandState {
  /** "not_running": it is installed, but its app is not open. */
  readonly state: "ok" | "missing" | "not_running" | "error";
  /** Of its targets, if all is well. */
  readonly count: number | null;
}

export class IslandHealth {
  readonly #command: IslandCommand;
  readonly #clock: Clock;
  /** One after the other. */
  readonly #queue = new Queue();
  /** So many look just now, or wait for their turn. */
  #count = 0;
  #last: IslandState = { state: "error", count: null };
  /** When it has answered, and when somebody has last looked whether an app that was closed is open. */
  #answered = -Infinity;
  #looked = -Infinity;

  constructor(command: IslandCommand, clock: Clock) {
    this.#command = command;
    this.#clock = clock;
  }

  async state(): Promise<IslandState> {
    if (!(await this.#command.isThere())) return { state: "missing", count: null };
    if (this.#count > 0 && this.#clock.now() - this.#answered < OLD_MS) return this.#last;
    this.#count += 1;
    try {
      return await this.#queue.run("", async () => {
        if (await this.#isDue()) await this.#renew();
        return this.#last;
      });
    } finally {
      this.#count -= 1;
    }
  }

  async #isDue(): Promise<boolean> {
    const now = this.#clock.now();
    const isOld = now - this.#answered >= KEPT_MS;
    if (this.#last.state !== "not_running" || (!isOld && now - this.#looked < LOOK_MS)) return isOld;
    this.#looked = now;
    return isOld || !(await this.#command.isAppClosed());
  }

  async #renew(): Promise<void> {
    this.#last = await this.#ask();
    const now = this.#clock.now();
    // An app that was just opened may need a moment, so it is asked again soon.
    const isEarly = this.#last.state === "error" && now - this.#looked < KEPT_MS;
    this.#answered = isEarly ? now - KEPT_MS + LOOK_MS : now;
  }

  /** By the rules of /targets, and nothing of what it says is told. */
  async #ask(): Promise<IslandState> {
    const said = await this.#command.ask(["start", "--list"], { seconds: LIMIT_SEC, leavesNothing: true });
    const listed = said?.exit === 0 ? targetRows(said.stdout) : null;
    if (listed !== null) return { state: "ok", count: listed.rows.length };
    return { state: (await this.#command.isAppClosed()) ? "not_running" : "error", count: null };
  }
}
