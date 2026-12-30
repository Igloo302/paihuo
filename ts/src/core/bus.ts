/** Tells those who want to know what has happened to a session: events, waits, batches, history. */

import { traceOf } from "../os/errors.ts";
import type { Entry } from "./frozen.ts";

/**
 * What has happened. "elsewhere": a session has begun on another machine, and nothing of it runs
 * here. "undo": a change could not be saved, and its caller has been told that it did not take
 * place.
 */
export type Why = "begin" | "elsewhere" | "progress" | "waiting" | "end" | "stop" | "expire" | "archive" | "remove" | "undo";

export interface Change {
  readonly sid: string;
  readonly why: Why;
  /** Undefined for a new session. */
  readonly before: Entry | undefined;
  /** Undefined for one that is gone. */
  readonly after: Entry | undefined;
}
export type Listener = (change: Change) => void;

export class Bus {
  readonly #say: (line: string) => void;
  #listeners: readonly Listener[] = [];
  readonly #news: Change[] = [];
  #isTelling = false;

  constructor(say: (line: string) => void) {
    this.#say = say;
  }

  on(listener: Listener): () => void {
    this.#listeners = [...this.#listeners, listener];
    return () => void (this.#listeners = this.#listeners.filter((other) => other !== listener));
  }

  /** Before it returns, all have heard of it, unless one of them has made this change itself. */
  tell(news: readonly Change[]): void {
    this.#news.push(...news);
    if (this.#isTelling) return; // First everybody hears of the one before it.
    this.#isTelling = true;
    for (let next = this.#news.shift(); next !== undefined; next = this.#news.shift()) {
      for (const listener of this.#listeners) this.#call(listener, next);
    }
    this.#isTelling = false;
  }

  #call(listener: Listener, change: Change): void {
    try {
      listener(change);
    } catch (error) {
      this.#say(`a listener has failed: ${traceOf(error)}`);
    }
  }
}
