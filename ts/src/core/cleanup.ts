/**
 * Removes sessions that are over and had no activity for some days (PAIHUO_KEEP_DAYS).
 *
 * First all of them are marked, then their logs go, and then their entries. If paihuo dies in
 * between, the entry is still there and the next pass removes it; the other way round nothing would
 * find the logs. A session on a node has no log here, and only the node knows its state.
 *
 * The conversations in handoffs/ go with their session. Those without one go after the same time.
 */

import type { Clock } from "../os/clock.ts";
import { describeError } from "../os/errors.ts";
import { isTruthy } from "../os/json.ts";
import type { Queue } from "../os/queue.ts";
import { isLocalSid } from "../os/text.ts";
import type { Entry } from "./frozen.ts";
import type { Handoffs } from "./handoffs.ts";
import { inboundTurns } from "./inbound.ts";
import type { Logs } from "./logs.ts";
import { begunSeconds, isKind, isOnNode, kindOf } from "./session.ts";
import type { Store } from "./store.ts";

const PASS_EVERY_MS = 3_600_000;
const DAY_SEC = 86_400;
/** So many sessions lose their files at the same time. */
const SIDE_BY_SIDE = 32;
/** The kinds that may take a message after the end. An ACP agent does so if it has a session. */
const GOES_ON = ["a2a", "cli", "grokbot", "gemini"];

export interface CleanUpParts {
  readonly store: Store;
  readonly logs: Logs;
  readonly handoffs: Handoffs;
  /** In which everything that needs a session for itself waits for its turn. */
  readonly queue: Queue;
  readonly clock: Clock;
  readonly say: (line: string) => void;
  /** 0 keeps everything. */
  readonly keepDays: number;
}

export class CleanUp {
  readonly #parts: CleanUpParts;
  #hasEnded = false;
  #callOff = (): void => undefined;

  constructor(parts: CleanUpParts) {
    this.#parts = parts;
  }

  /** One pass now, and one every hour from then on. */
  async begin(): Promise<void> {
    if (this.#parts.keepDays === 0) return;
    await this.pass();
    this.#plan();
  }

  end(): void {
    this.#hasEnded = true;
    this.#callOff();
  }

  #plan(): void {
    if (this.#hasEnded) return;
    this.#callOff = this.#parts.clock.after(PASS_EVERY_MS, () => {
      const failed = (error: unknown): void => this.#parts.say(`cannot remove old sessions: ${describeError(error)}`);
      void this.pass().catch(failed).then(() => this.#plan());
    });
  }

  async pass(): Promise<void> {
    const { store, handoffs, queue, clock, keepDays } = this.#parts;
    const oldest = clock.date() / 1000 - keepDays * DAY_SEC;
    const old = store.entries().filter(([sid, entry]) => this.#mayGo(sid, entry, oldest)).map(([sid]) => sid);
    const said = new Set<string>(); // A full disk says the same of each session.
    // Not some and then some more: each write of registry.json is one of all sessions.
    const marked = await Promise.all(old.map((sid) => queue.run(sid, () => this.#mark(sid, oldest, said))));
    const ready = old.filter((_, index) => marked[index]);
    const gone = new Set<string>();
    for (let at = 0; at < ready.length && !this.#hasEnded; at += SIDE_BY_SIDE) {
      const some = ready.slice(at, at + SIDE_BY_SIDE);
      const empty = await Promise.all(some.map((sid) => this.#empty(sid, said)));
      some.filter((_, index) => empty[index]).forEach((sid) => gone.add(sid));
    }
    if (gone.size > 0) {
      store.remove(gone);
      await store.saved().catch((error: unknown) => said.add(`cannot forget old sessions: ${describeError(error, null)}`));
    }
    const left = await handoffs.cleanUp(oldest, gone, (sid) => store.get(sid) !== undefined);
    left.forEach((problem) => said.add(problem));
    for (const line of said) this.#parts.say(line);
  }

  /** As far as the entry tells. An unknown time is never old enough. */
  #mayGo(sid: string, entry: Entry, oldest: number): boolean {
    return (this.#isOver(sid, entry) || isOnNode(entry)) && (begunSeconds(entry) ?? Infinity) < oldest;
  }

  /**
   * A finished session of ours that nothing will write to again. One with a remote agent never
   * expires by itself. The sid becomes the name of a file, so it has to look like one of ours.
   */
  #isOver(sid: string, entry: Entry): boolean {
    const isOurs = isLocalSid(sid) && kindOf(entry) !== null;
    const hasEnded = isTruthy(entry.get("expired")) || isKind(entry, "a2a");
    return isOurs && hasEnded && !this.#parts.store.isRunning(sid);
  }

  /** Whether a session still goes, now that it is its turn. From then on nothing begins in it. */
  async #mark(sid: string, oldest: number, said: Set<string>): Promise<boolean> {
    const { store, logs } = this.#parts;
    const entry = store.get(sid); // It may have got a message since.
    if (entry === undefined || !this.#mayGo(sid, entry, oldest)) return false;
    if (!this.#isOver(sid, entry)) return true;
    if (((await logs.lastWritten(sid)) ?? 0) >= oldest || store.get(sid) !== entry) return false;
    // It takes no message from now on, also after a crash: a turn must not begin without its past.
    const canGoOn = GOES_ON.includes(kindOf(entry) ?? "") || isTruthy(entry.get("session"));
    try {
      if (canGoOn) await store.record(sid, "expire", { expired: true, removed: true });
      return true;
    } catch (error) {
      said.add(`cannot expire old sessions: ${describeError(error, null)}`);
      return false;
    }
  }

  /** Deletes the files of a session. False if some are left. */
  async #empty(sid: string, said: Set<string>): Promise<boolean> {
    const { store, logs } = this.#parts;
    const entry = store.get(sid);
    if (entry === undefined || !this.#isOver(sid, entry)) return true; // On a node: it has none here.
    const problems = await logs.remove(sid, inboundTurns(entry).length);
    problems.forEach((problem) => said.add(problem));
    return problems.length === 0;
  }
}
