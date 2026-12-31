/**
 * Writes a tar. The program `tar` of a Mac and that of Linux write other bytes for the same files,
 * and both write down who has packed them and when.
 */

import { Problem } from "./problem.ts";

/** A plain file in a package. */
export interface Packed {
  /** With "/", and without one at the beginning. */
  readonly path: string;
  readonly data: Uint8Array;
  readonly mode: 0o644 | 0o755;
}

const BLOCK = 512;
const PATH_MAX = 100;
/** The date that npm gives to all files. At 0, `tar` would complain that they are too old. */
const DATE = Date.parse("1985-10-26T08:15:00Z") / 1000;

/** The files in the order of their names, with one date, no owner, and nothing else. */
export function tar(files: readonly Packed[]): Buffer {
  const sorted = files.toSorted((one, two) => Buffer.compare(Buffer.from(one.path), Buffer.from(two.path)));
  const twice = sorted.find(({ path }, at) => path === sorted[at + 1]?.path);
  if (twice !== undefined) throw new Problem(`there are two files for ${twice.path}`);
  const blocks = sorted.flatMap((file) => [header(file), file.data, Buffer.alloc(-file.data.length & (BLOCK - 1))]);
  return Buffer.concat([...blocks, Buffer.alloc(2 * BLOCK)]);
}

/** See "ustar Interchange Format" in the description of pax by POSIX. */
function header({ path, data, mode }: Packed): Buffer {
  if (path.length > PATH_MAX || !/^[!-~]+$/.test(path)) {
    throw new Problem(`${path}: the name of a file in a package has up to ${PATH_MAX} characters of ASCII, and no spaces`);
  }
  const block = Buffer.alloc(BLOCK);
  block.write(path, 0);
  block.write(octal(mode, 7), 100);
  block.write(octal(0, 7), 108); // The number of the owner, and then that of the group.
  block.write(octal(0, 7), 116);
  block.write(octal(data.length, 11), 124);
  block.write(octal(DATE, 11), 136);
  block.write("0", 156); // A plain file.
  block.write("ustar\u000000", 257);
  // The sum of all bytes, with spaces in its own place.
  block.fill(" ", 148, 156);
  block.write(`${octal(block.reduce((sum, byte) => sum + byte, 0), 6)}\0 `, 148);
  return block;
}

function octal(value: number, digits: number): string {
  return value.toString(8).padStart(digits, "0");
}
