/** What an agent says on stderr: the first of it goes into the log, and the end of it is for the user. */

import { fstatSync, writeSync } from "node:fs";

import { describeError } from "../os/errors.ts";
import type { Lock } from "../os/lock.ts";
import { Room } from "../os/output.ts";
import { strip } from "../os/text.ts";

/** Bytes in the log of a session, whose agent may have been started several times. */
const LOG_MAX = 2_000_000;
/** Of the end. */
const LAST_MAX = 2000;

export class ErrorLog {
  readonly #lock: Lock;
  readonly #say: (line: string) => void;
  /** So many bytes of the end are kept. */
  readonly #most: number;
  /** With what an earlier agent has written. */
  #size: number;
  /** The end, and up to as much again of what came before it: else each word would move all of it. */
  readonly #last = new Room();
  #isOpen = true;

  constructor(lock: Lock, say: (line: string) => void, most = LAST_MAX) {
    this.#lock = lock;
    this.#say = say;
    this.#most = most;
    this.#size = fstatSync(lock.fd).size;
  }

  readonly read = (piece: Buffer): void => {
    this.#keep(piece.subarray(-this.#most));
    this.#size += piece.length;
    if (!this.#isOpen || this.#size > LOG_MAX) return;
    try {
      writeSync(this.#lock.fd, piece);
    } catch (error) {
      this.#isOpen = false; // They only explain: a full disk is no reason to end the agent.
      this.#say(`cannot write a log: ${describeError(error)}`);
    }
  };

  last(): string {
    return strip(this.#last.copy().subarray(-this.#most).toString("utf8"));
  }

  #keep(piece: Buffer): void {
    if (this.#last.length + piece.length > 2 * this.#most) {
      const end = this.#last.copy().subarray(-this.#most);
      this.#last.clear();
      this.#last.add(end);
    }
    this.#last.add(piece);
  }

  /** Gives the lock back. */
  async close(): Promise<void> {
    this.#isOpen = false;
    await this.#lock.release().catch((error: unknown) => this.#say(describeError(error)));
  }
}
