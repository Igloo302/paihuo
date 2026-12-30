/**
 * The files of an installation: private, whole after a crash, read and written with limits.
 *
 * They hold the key, the sessions and what agents have said. What somebody else may read, what is
 * half written and what is larger than anybody expected are the three things that go wrong here.
 * Errors of the system come through as they are; errors.ts has the words for them.
 */

import { closeSync, constants, fstatSync, openSync, writeFileSync } from "node:fs";
import { chmod, link, lstat, mkdir, open, rename, rm, stat } from "node:fs/promises";
import type { FileHandle } from "node:fs/promises";
import { basename, resolve } from "node:path";

import { errorCode, unlessGone } from "./errors.ts";
import { Queue } from "./queue.ts";
import { logText, splitHalf, splitLines } from "./text.ts";

const OWNER_ONLY = 0o600;
const OWNER_ONLY_FOLDER = 0o700;
const OTHERS = 0o077;
export const LOG_MAX = 2_000_000;
const LOG_FULL = "\n[truncated at 2MB]\n";
const TAIL_MAX = 262_144;
const PIECE = 262_144;
const [LF, CR, SPACE] = [0x0a, 0x0d, 0x20];
const { O_APPEND, O_CREAT, O_EXCL, O_NOFOLLOW, O_NONBLOCK, O_RDONLY, O_RDWR, O_TRUNC, O_WRONLY } = constants;

/** What is in the place of a file is a folder, a pipe or a device. */
export class NotAFileError extends Error {
  override readonly name = "NotAFileError";

  constructor(path: string) {
    super(`${basename(path)} is not a file`);
  }
}

// Two writes of one file at once would use the same name for the new one. The lock of the folder
// keeps other processes out.
const writes = new Queue();

/**
 * Writes a whole file that only its owner can read. Until the new one is on the disk, the old one
 * is there, so a crash or a full disk never leaves half of one. A link is replaced, not followed.
 */
export async function replaceFile(path: string, content: string | Uint8Array): Promise<void> {
  const file = resolve(path);
  await writes.run(file, () => writeBeside(file, content, (next) => rename(next, file)));
}

/**
 * Creates a file with this content. False if there is one, or somebody else was faster. An empty
 * one in place of the key would keep paihuo from starting, so it gets its name when it is whole.
 */
export async function createPrivate(path: string, content: string): Promise<boolean> {
  const file = resolve(path);
  return writes.run(file, async () => {
    if ((await unlessGone(lstat(file))) !== undefined) return false; // Even a link into nowhere.
    return writeBeside(file, content, (next) => nameIt(next, file));
  });
}

/** Writes a new file next to `path`, waits until it is on the disk, and lets `place` place it. */
async function writeBeside<T>(
  path: string,
  content: string | Uint8Array,
  place: (next: string) => Promise<T>,
): Promise<T> {
  const next = `${path}.tmp`;
  await rm(next, { force: true }); // A crash may have left it, with any rights.
  const file = await open(next, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW, OWNER_ONLY);
  try {
    try {
      await file.chmod(OWNER_ONLY); // The umask may have taken away more.
      await file.writeFile(content);
      await file.sync();
    } finally {
      await file.close();
    }
    return await place(next);
  } finally {
    await rm(next, { force: true }).catch(() => undefined); // An error before that counts more.
  }
}

/** Gives a file its name, but never that of another one. False if there is one. */
async function nameIt(next: string, path: string): Promise<boolean> {
  try {
    await link(next, path);
    return true;
  } catch (error) {
    if (errorCode(error) === "EEXIST") return false;
    if (errorCode(error) === "ENOENT") throw error;
  }
  // Some disks know no hard links. There an empty file keeps the name for a moment.
  try {
    await (await open(path, O_WRONLY | O_CREAT | O_EXCL, OWNER_ONLY)).close();
  } catch (error) {
    if (errorCode(error) === "EEXIST") return false;
    throw error;
  }
  await rename(next, path);
  return true;
}

/** Takes the rights of everybody but the owner from a file that has been there before. */
export async function makePrivate(path: string): Promise<void> {
  const { mode } = await stat(path);
  if ((mode & OTHERS) !== 0) await chmod(path, OWNER_ONLY);
}

/** Creates a folder if needed. False if others can still open it: some disks know no rights. */
export async function ensurePrivateFolder(path: string): Promise<boolean> {
  await mkdir(path, { recursive: true, mode: OWNER_ONLY_FOLDER });
  await chmod(path, OWNER_ONLY_FOLDER).catch(() => undefined); // The next line tells.
  return ((await stat(path)).mode & OTHERS) === 0;
}

/** A descriptor to write to, for the output of an agent. Whoever opens it has to close it. */
export function openPrivate(path: string, how: "append" | "empty"): number {
  // O_NONBLOCK: else a pipe that nobody reads would stop all of paihuo, and for ever.
  const flags = O_WRONLY | O_CREAT | O_NONBLOCK | (how === "append" ? O_APPEND : O_TRUNC);
  let fd: number;
  try {
    fd = openSync(path, flags, OWNER_ONLY);
  } catch (error) {
    throw errorCode(error) === "ENXIO" ? new NotAFileError(path) : error; // Such a pipe.
  }
  if (fstatSync(fd).isFile()) return fd;
  closeSync(fd);
  throw new NotAFileError(path);
}

/**
 * What an agent says in one turn, as it comes. After `most` bytes only a note follows.
 *
 * It writes at once and not in the background: whoever asks for the log a moment later sees all
 * of it, and an error stops the one who has written.
 */
export class LimitedLog {
  readonly #path: string;
  readonly #most: number;
  #used = 0;
  #full = false;
  #half = "";

  constructor(path: string, most = LOG_MAX) {
    this.#path = path;
    this.#most = most;
  }

  get full(): boolean {
    return this.#full;
  }

  /** Empties the log for a new turn. */
  begin(): void {
    closeSync(openPrivate(this.#path, "empty"));
    this.#used = 0;
    this.#full = false;
    this.#half = "";
  }

  append(text: string): void {
    const [whole, half] = splitHalf(this.#half + text);
    this.#half = half; // The other half of the character may come next.
    this.#write(whole);
  }

  end(): void {
    const half = this.#half;
    this.#half = "";
    this.#write(half);
  }

  #write(text: string): void {
    if (this.#full || text === "") return;
    const bytes = Buffer.from(text);
    const room = this.#most - this.#used;
    this.#full = bytes.length > room;
    this.#used += bytes.length;
    const kept = this.#full ? Buffer.concat([wholeStart(bytes, room), Buffer.from(LOG_FULL)]) : bytes;
    const fd = openPrivate(this.#path, "append");
    try {
      writeFileSync(fd, kept);
    } finally {
      closeSync(fd);
    }
  }
}

/**
 * Gives a text file, which may be new, a last line, in the place of the line ends that are there.
 * Not with replaceFile(): after a crash its copy could stay, with all that an agent has said, and
 * nothing would ever delete it.
 */
export async function addLastLine(path: string, line: string): Promise<void> {
  const file = await open(path, O_RDWR | O_CREAT | O_NONBLOCK, OWNER_ONLY);
  try {
    const found = await file.stat();
    if (!found.isFile()) throw new NotAFileError(path);
    const end = await endOf(file, found.size, (bytes) => bytes.findLastIndex((byte) => byte !== LF && byte !== CR));
    const { bytesWritten } = await file.write(`${end === 0 ? "" : "\n"}${line}\n`, end);
    await file.truncate(end + bytesWritten);
  } finally {
    await file.close();
  }
}

/** Where the last byte ends that `find` wants, of the first `size` bytes; 0 if there is none. */
async function endOf(file: FileHandle, size: number, find: (bytes: Buffer) => number): Promise<number> {
  for (let end = size; end > 0; end = Math.max(0, end - PIECE)) {
    const start = Math.max(0, end - PIECE);
    const last = find(await bytesFrom(file, start, end - start));
    if (last >= 0) return start + last + 1;
  }
  return 0;
}

export interface Piece {
  readonly bytes: Buffer;
  /** Whether the file has more than that. */
  readonly cut: boolean;
}

/**
 * The first bytes of a file, or of its last line that is not blank, however long that is, without
 * half a character at the end. Null if there is no file.
 */
export function readStart(path: string, most: number, of: "file" | "last line" = "file"): Promise<Piece | null> {
  return withFile(path, async (file, size) => {
    const end = of === "file" ? 0 : await endOf(file, size, (bytes) => bytes.findLastIndex((byte) => byte > SPACE));
    const start = await endOf(file, end, (bytes) => Math.max(bytes.lastIndexOf(LF), bytes.lastIndexOf(CR)));
    const bytes = await bytesFrom(file, start, most + 1);
    const cut = bytes.length > most;
    return { bytes: cut ? wholeStart(bytes, most) : bytes, cut };
  });
}

/** The last bytes of a file, or of its first `of`, without half a character at the start. Null if there is no file. */
export function readEnd(path: string, most: number, of = Infinity): Promise<Piece | null> {
  return withFile(path, async (file, all) => {
    const size = Math.min(all, of);
    const cut = size > most;
    const bytes = await bytesFrom(file, cut ? size - most : 0, Math.min(of, most));
    let start = 0;
    while (cut && isInside(bytes[start])) start += 1;
    return { bytes: bytes.subarray(start), cut };
  });
}

/** The last lines of a log that may be very large; none if there is no file. */
export async function readLastLines(path: string, count: number, most = TAIL_MAX): Promise<string[]> {
  const end = await readEnd(path, most);
  if (end === null) return [];
  const lines = splitLines(logText(end.bytes));
  const whole = end.cut ? lines.slice(1) : lines;
  return whole.slice(Math.max(0, whole.length - count));
}

async function withFile<T>(path: string, read: (file: FileHandle, size: number) => Promise<T>): Promise<T | null> {
  // O_NONBLOCK: else a pipe could keep us waiting for ever.
  const file = await unlessGone(open(path, O_RDONLY | O_NONBLOCK));
  if (file === undefined) return null;
  try {
    const found = await file.stat();
    if (!found.isFile()) throw new NotAFileError(path);
    return await read(file, found.size);
  } finally {
    await file.close();
  }
}

/** Up to `most` bytes from a place on. Fewer only at the end of the file. */
async function bytesFrom(file: FileHandle, start: number, most: number): Promise<Buffer> {
  const pieces: Buffer[] = [];
  let count = 0;
  while (count < most) {
    const room = Buffer.allocUnsafe(Math.min(PIECE, most - count));
    const { bytesRead } = await file.read(room, 0, room.length, start + count);
    if (bytesRead === 0) break;
    pieces.push(room.subarray(0, bytesRead));
    count += bytesRead;
  }
  return Buffer.concat(pieces);
}

/** Whether a byte belongs to a character that has begun before it. */
function isInside(byte: number | undefined): boolean {
  return byte !== undefined && (byte & 0xc0) === 0x80;
}

/** The first bytes of a UTF-8 text, fewer if the last character does not fit as a whole. */
function wholeStart(bytes: Buffer, most: number): Buffer {
  let end = Math.max(0, Math.min(most, bytes.length));
  while (end > 0 && isInside(bytes[end])) end -= 1;
  return bytes.subarray(0, end);
}
