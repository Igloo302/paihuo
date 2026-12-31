/**
 * Reads what an agent writes, no faster than somebody takes it and no more than fits.
 *
 * An agent may write gigabytes, or one line without an end. Its output comes in pieces, and the
 * next one is not read before the reader is done with the last: then the agent has to wait, and
 * our memory does not fill up.
 */

import type { Readable } from "node:stream";

import { sleep } from "./clock.ts";
import type { Clock } from "./clock.ts";
import type { Piece } from "./files.ts";

const LOOK_MS = 20;
/** So long a program that a command has left behind may still hold its output open. */
export const CHILD_WAIT_MS = 1000;
/** And so many bytes may still come. What the command itself has left in the sockets is far less. */
const LEFT_MAX = 4_000_000;
const NEWLINE = 10;

/** Takes the next piece. While its promise is open, nothing more is read. */
export type Reader = (piece: Buffer) => void | Promise<void>;

/** The agent has written what nobody can take. */
export class OutputError extends Error {
  override readonly name = "OutputError";
}

/**
 * Bytes that come one after the other. Adding a few to many does not copy all of them, and pieces
 * of one byte take no more memory than others: a Buffer for each would take 200 times as much.
 */
export class Room {
  #bytes = Buffer.alloc(0);
  #used = 0;

  get length(): number {
    return this.#used;
  }

  add(piece: Buffer): void {
    const used = this.#used + piece.length;
    if (used > this.#bytes.length) {
      const larger = Buffer.allocUnsafe(Math.max(used, 2 * this.#bytes.length));
      this.#bytes.copy(larger, 0, 0, this.#used);
      this.#bytes = larger;
    }
    piece.copy(this.#bytes, this.#used);
    this.#used = used;
  }

  /** A copy, because the room may be used again. */
  copy(): Buffer {
    return Buffer.from(this.#bytes.subarray(0, this.#used));
  }

  clear(): void {
    this.#used = 0;
  }
}

/** Gives out an output line by line, without the "\n". What follows the last one is no line. */
export function byLines(most: number, take: (line: Buffer) => void | Promise<void>): Reader {
  const line = new Room();
  return async (piece) => {
    let start = 0;
    while (start < piece.length) {
      const end = piece.indexOf(NEWLINE, start);
      const part = piece.subarray(start, end < 0 ? piece.length : end);
      if (line.length + part.length > most) throw new OutputError(`a line is larger than ${most} bytes`);
      line.add(part);
      if (end < 0) return;
      const whole = line.copy();
      line.clear();
      start = end + 1;
      await take(whole);
    }
  };
}

/** Keeps the first bytes of an output and drops the rest, so that the agent can go on. */
export function keepFirst(most: number): { readonly read: Reader; readonly kept: () => Piece } {
  const room = new Room();
  let cut = false;
  const read: Reader = (piece) => {
    const free = most - room.length;
    cut ||= piece.length > free;
    room.add(piece.subarray(0, free));
  };
  return { read, kept: () => ({ bytes: room.copy(), cut }) };
}

/** One output of a running agent, and the reader that it goes to. */
export class Output {
  readonly #stream: Readable;
  readonly #failed: () => void;
  /** What the reader does with the last piece, while it does it. */
  #taking: Promise<void> | null = null;
  #count = 0;
  #over = false;
  #left = false;
  #fault: Error | null = null;

  /** Resolved after the last piece was taken. The agent may close its output and go on. */
  readonly ended: Promise<void>;

  /** `failed` is called if the reader throws. Nobody takes the output any more then. */
  constructor(stream: Readable, read: Reader, failed: () => void) {
    this.#stream = stream;
    this.#failed = failed;
    this.ended = this.#pump(read);
  }

  get fault(): Error | null {
    return this.#fault;
  }

  async #pump(read: Reader): Promise<void> {
    try {
      for await (const piece of this.#stream) {
        this.#count += (piece as Buffer).length;
        this.#taking = (async () => read(piece as Buffer))();
        await this.#taking;
        this.#taking = null;
      }
    } catch (error) {
      if (this.#left) return; // We have closed it ourselves.
      this.#fault = error instanceof Error ? error : new Error(String(error));
      this.#failed();
    } finally {
      this.#over = true;
    }
  }

  /**
   * Waits for the end, once the command is over. True if there was none: something that the
   * command has left behind holds it open. Only the time without output counts, all in all, so a
   * slow reader loses nothing. One that goes on writing is cut off after a number of bytes.
   *
   * Nothing counts as long as `isEnding` says so: then the others of the group have been asked to
   * end. They may still save their work, and a line that nobody takes would end them before that.
   */
  async finish(clock: Clock, isEnding: () => boolean): Promise<boolean> {
    let idle = 0;
    let most = 0;
    let counts = false;
    while (!this.#over) {
      const didCount = counts;
      counts = !isEnding();
      // Also at the first look that counts: much may have come since the one before it.
      if (!counts || !didCount) most = this.#count + LEFT_MAX;
      else if (this.#taking === null) idle += LOOK_MS;
      if (idle >= CHILD_WAIT_MS || this.#count > most) break;
      await this.#taking?.catch(() => undefined); // #pump() has the error.
      await sleep(clock, LOOK_MS);
    }
    this.#left = !this.#over;
    this.#stream.destroy();
    return this.#left;
  }
}
