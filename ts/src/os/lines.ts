/**
 * The lines of a file that somebody else writes, and that may have hundreds of megabytes.
 *
 * It is read piece by piece, so others get their answers meanwhile and it never is in memory as a
 * whole. What is there at the beginning counts: the program that owns it may go on writing.
 */

import { constants } from "node:fs";
import { lstat, open } from "node:fs/promises";
import type { FileHandle } from "node:fs/promises";

import { unlessGone } from "./errors.ts";
import { NotAFileError } from "./files.ts";
import { Room } from "./output.ts";

const PIECE = 262_144;
/** Of one line, in bytes. A message with pictures in it may have some millions. */
const LINE_MAX = 32_000_000;
const NEWLINE = 10;
const { O_NOFOLLOW, O_NONBLOCK, O_RDONLY } = constants;

/** Somebody has made a file shorter while it was read. What was read may be from both versions. */
export class ShrunkError extends Error {
  override readonly name = "ShrunkError";

  constructor() {
    super("it was changed while it was read");
  }
}

export interface Line {
  /** Where it begins, in bytes. */
  readonly at: number;
  /** Without the end of the line. Null if it is too long. It may be a view of a larger piece. */
  readonly bytes: Buffer | null;
  /** Whether its end is there; only the last one may have none. */
  readonly isWhole: boolean;
}

export class LinesFile {
  readonly #file: FileHandle;
  /** At the time it was opened. */
  readonly size: number;

  /** Only for reading, and without any lock. A link is not followed: ELOOP. */
  static async open(path: string): Promise<LinesFile> {
    const file = await open(path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK);
    try {
      const found = await file.stat();
      if (!found.isFile()) throw new NotAFileError(path);
      return new LinesFile(file, found.size);
    } catch (error) {
      await file.close();
      throw error;
    }
  }

  private constructor(file: FileHandle, size: number) {
    this.#file = file;
    this.size = size;
  }

  close(): Promise<void> {
    return this.#file.close();
  }

  /** From the first line that begins at `start` or later, up to the byte `end`. */
  async *lines(start = 0, end = this.size, most = LINE_MAX): AsyncGenerator<Line> {
    // The byte before tells whether a line begins here. If not, the rest of that one is left out.
    let isRest = start > 0;
    let place = Math.max(0, start - 1);
    let at = place;
    const room = new Room();
    while (place < end) {
      const piece = await this.#read(place, Math.min(PIECE, end - place));
      let from = 0;
      for (let to = piece.indexOf(NEWLINE); to >= 0; to = piece.indexOf(NEWLINE, from)) {
        if (!isRest) yield { at, bytes: joined(room, piece.subarray(from, to), at, place + to, most), isWhole: true };
        isRest = false;
        room.clear();
        from = to + 1;
        at = place + from;
      }
      place += piece.length;
      if (!isRest && place - at <= most) room.add(piece.subarray(from));
    }
    if (at < end && !isRest) yield { at, bytes: joined(room, Buffer.alloc(0), at, end, most), isWhole: false };
  }

  /** Up to `count` bytes from a place on: how a line begins that is too long. */
  bytesAt(place: number, count: number): Promise<Buffer> {
    return this.#read(place, Math.min(count, this.size - place));
  }

  async #read(place: number, count: number): Promise<Buffer> {
    const { bytesRead, buffer } = await this.#file.read(Buffer.allocUnsafe(count), 0, count, place);
    if (bytesRead === 0) throw new ShrunkError();
    return buffer.subarray(0, bytesRead);
  }
}

/** A whole line: what is in the room, and its last bytes. Null if it is too long. */
function joined(room: Room, last: Buffer, at: number, to: number, most: number): Buffer | null {
  if (to - at > most) return null;
  if (room.length === 0) return last;
  room.add(last);
  return room.copy();
}

/** Changes whenever somebody writes the file: its size and its time. Null if there is none. */
export async function stampOf(path: string): Promise<string | null> {
  const found = await unlessGone(lstat(path, { bigint: true }));
  return found === undefined ? null : `${found.size} ${found.mtimeNs}`;
}
