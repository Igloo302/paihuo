/**
 * Puts what has changed into one file, one write after the other.
 *
 * While a write runs, all that changes meanwhile waits for the next one. A write that has failed is
 * repeated, with the next change or after a while.
 */

import { basename } from "node:path";

import type { Clock } from "../os/clock.ts";
import { describeError } from "../os/errors.ts";

const RETRY_MS = 15_000;

/** Writes a whole file, or leaves the old one and fails. */
export type Disk = (path: string, text: string) => Promise<void>;

export interface WriterParts {
  readonly path: string;
  /** What the file has to say now. */
  readonly text: () => string;
  readonly disk: Disk;
  readonly clock: Clock;
  readonly say: (line: string) => void;
}

interface Waiting {
  /** How many changes have to be on the disk. */
  readonly count: number;
  readonly resolve: () => void;
  readonly reject: (error: unknown) => void;
}

export class Writer {
  readonly #parts: WriterParts;
  // What was read counts as a change: the first write shows whether the disk takes it.
  #changes = 1;
  #written = 0;
  #waiting: Waiting[] = [];
  #isWriting = false;
  #hasFailed = false;
  #callOffRetry = (): void => undefined;

  constructor(parts: WriterParts) {
    this.#parts = parts;
  }

  /** How many there were so far. */
  get changes(): number {
    return this.#changes;
  }

  /** Whether all of them are on the disk. */
  get isDone(): boolean {
    return this.#written >= this.#changes;
  }

  /** So many more changes. */
  note(count: number): void {
    this.#changes += count;
    this.#wake();
  }

  /** All changes so far are on the disk. `undo` is called if that refuses them, and before it is asked again. */
  saved(undo = (): void => undefined): Promise<void> {
    const { promise, resolve, reject } = Promise.withResolvers<void>();
    const refused = (error: unknown): void => {
      undo();
      reject(error);
    };
    this.#waiting.push({ count: this.#changes, resolve, reject: refused });
    this.#wake();
    return promise;
  }

  /** What could not be written until now is not tried again. */
  end(): void {
    this.#callOffRetry();
  }

  #wake(): void {
    if (this.#isWriting) return;
    this.#isWriting = true;
    this.#callOffRetry();
    void this.#write();
  }

  /** Writes until all is on the disk, or the disk refuses it and nobody waits for more. */
  async #write(): Promise<void> {
    await null; // What else changes right now goes into the same write.
    let hasFailed: boolean;
    do {
      const count = this.#changes;
      const fault = await this.#attempt();
      hasFailed = fault !== null;
      if (fault === null) this.#written = count;
      const ready = this.#waiting.filter((waiting) => waiting.count <= count);
      this.#waiting = this.#waiting.filter((waiting) => waiting.count > count);
      for (const { resolve, reject } of ready) {
        if (fault === null) resolve();
        else reject(fault.error);
      }
    } while (hasFailed ? this.#waiting.length > 0 : this.#written < this.#changes);
    this.#isWriting = false;
    if (hasFailed) this.#callOffRetry = this.#parts.clock.after(RETRY_MS, () => this.#wake());
  }

  /** Writes what is there now. Null if that has worked. It tells only the first of many errors. */
  async #attempt(): Promise<{ readonly error: unknown } | null> {
    const { path, text, disk, say } = this.#parts;
    try {
      await disk(path, text());
      this.#hasFailed = false;
      return null;
    } catch (error) {
      if (!this.#hasFailed) say(`cannot save ${basename(path)}: ${describeError(error, null)}; it will be tried again`);
      this.#hasFailed = true;
      return { error };
    }
  }
}
