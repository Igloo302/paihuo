/**
 * Waits until something is over.
 *
 * Nobody looks again and again: the Store tells of every change, so a wait costs a listener and a
 * timer. Only somebody who tells nothing by himself has to be asked, as Vibe Island. What a wait
 * says is over is on the disk, or the disk does not take it: otherwise a crash could make a turn
 * that has failed of one that was told to be done.
 */

import { unlessEnded } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { STOPPING } from "./answer.ts";
import type { Answer, Caller } from "./answer.ts";
import type { Store } from "./store.ts";

/** What there is to say at one moment. */
export interface Look<T = Answer> {
  readonly isOver: boolean;
  readonly answer: () => T;
}

/** Somebody who has to be asked what the sessions do, because the Store does not know it. */
export interface Asked {
  /** When to ask him again, by the clock, if the wait is over at `end`. */
  next(end: number): number;
  /** An answer ends the wait: something is wrong, and nobody knows more. */
  ask(): Promise<Answer | null>;
}

/** Calls `wake` whenever something has happened that may end a wait. Returns a function that ends that. */
export type Listen = (wake: () => void) => () => void;

export function changesOf(store: Store, sids: readonly string[]): Listen {
  const all = new Set(sids);
  return (wake) => store.on(({ sid }) => {
    if (all.has(sid)) wake();
  });
}

export interface UntilParts {
  readonly store: Store;
  readonly clock: Clock;
  /** Aborted when paihuo ends. What has ended until then is still told. */
  readonly ending: AbortSignal;
}

/**
 * Looks now, and again whenever there is news, until all is over or the time is up; `timeout` is in
 * seconds. Each look and its answer are of one moment, and `asked` comes before the first one.
 * Throws the reason of `gone` as soon as that is aborted.
 */
export async function untilOver<T = Answer>(
  { store, clock, ending }: UntilParts,
  { gone }: Pick<Caller, "gone">,
  listen: Listen,
  timeout: number,
  look: () => Look<T>,
  asked: Asked | null = null,
): Promise<T | Answer> {
  const end = clock.now() + timeout * 1000;
  for (;;) {
    if (asked !== null && clock.now() >= asked.next(end)) {
      const trouble = await unlessEnded([gone, ending], asked.ask());
      if (trouble) return trouble;
      gone.throwIfAborted();
      if (trouble === undefined) return STOPPING; // Before it has told anything.
    }
    let seen = look();
    if (seen.isOver) {
      await store.saved().catch(() => undefined); // The writer has told why.
      seen = look(); // The next turn may have begun meanwhile.
    }
    gone.throwIfAborted(); // Not earlier: from here on to news() nothing can come in between.
    if (seen.isOver || clock.now() >= end) return seen.answer();
    if (ending.aborted) return STOPPING;
    await news(clock, listen, [gone, ending], Math.min(end, asked?.next(end) ?? end) - clock.now());
  }
}

/**
 * An answer that tells what sessions do, when all of that is on the disk or the disk has refused
 * it. As in untilOver(): a crash could make a failure of a turn that somebody was told to be done.
 */
export async function onceSaved<T>(store: Store, answer: T | Promise<T>): Promise<T> {
  const found = await answer;
  await store.saved().catch(() => undefined); // The writer has told why.
  return found;
}

/** Until there is something new, the time is up, or there is no reason to wait any more. */
async function news(clock: Clock, listen: Listen, ends: readonly AbortSignal[], ms: number): Promise<void> {
  const { promise, resolve } = Promise.withResolvers<void>();
  const wake = (): void => resolve();
  const unlisten = listen(wake);
  const callOff = clock.after(ms, wake);
  for (const signal of ends) signal.addEventListener("abort", wake);
  try {
    await promise;
  } finally {
    unlisten();
    callOff();
    for (const signal of ends) signal.removeEventListener("abort", wake);
  }
}
