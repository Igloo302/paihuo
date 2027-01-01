/**
 * What the system says about an error, in the words of the Python version.
 *
 * They end up in answers, in registry.json and in stderr.log, where people and the `paihuo`
 * command look for them. Node says most of them in its own way.
 */

import { constants } from "node:os";
import { getSystemErrorMap } from "node:util";

import { pythonRepr } from "./text.ts";

/** [on a Mac, on Linux] where the words are not those of Node with a capital letter. */
const WORDS: Readonly<Record<string, readonly [string, string]>> = {
  EADDRNOTAVAIL: ["Can't assign requested address", "Cannot assign requested address"],
  EAI_AGAIN: ["Temporary failure in name resolution", "Temporary failure in name resolution"],
  EBUSY: ["Resource busy", "Device or resource busy"],
  EDQUOT: ["Disc quota exceeded", "Disk quota exceeded"],
  EEXIST: ["File exists", "File exists"],
  EHOSTUNREACH: ["No route to host", "No route to host"],
  EIO: ["Input/output error", "Input/output error"],
  EISDIR: ["Is a directory", "Is a directory"],
  ELOOP: ["Too many levels of symbolic links", "Too many levels of symbolic links"],
  ENAMETOOLONG: ["File name too long", "File name too long"],
  ENFILE: ["Too many open files in system", "Too many open files in system"],
  ENOEXEC: ["Exec format error", "Exec format error"],
  ENOMEM: ["Cannot allocate memory", "Cannot allocate memory"],
  ENOTCONN: ["Socket is not connected", "Transport endpoint is not connected"],
  ENOTFOUND: ["nodename nor servname provided, or not known", "Name or service not known"],
  ENOTSUP: ["Operation not supported", "Operation not supported"],
  ENXIO: ["Device not configured", "No such device or address"],
  ETIMEDOUT: ["Operation timed out", "Connection timed out"],
  ETXTBSY: ["Text file busy", "Text file busy"],
  EXDEV: ["Cross-device link", "Invalid cross-device link"],
};

/** The code of an error of the system or of Node, such as "ENOENT"; "" if it has none. */
export function errorCode(error: unknown): string {
  const code = error instanceof Object && "code" in error ? error.code : "";
  return typeof code === "string" ? code : "";
}

/** What it gives, or undefined if there is no such file (any more). */
export async function unlessGone<T>(work: Promise<T>): Promise<T | undefined> {
  try {
    return await work;
  } catch (error) {
    if (errorCode(error) === "ENOENT") return undefined;
    throw error;
  }
}

/** What `exc.strerror` is in Python; of any other error its own message. */
export function systemWords(error: unknown): string {
  const number = numberOf(error);
  // Node does not know every error by name, such as that of a full quota.
  const named = Object.entries(constants.errno).find(([name, value]) => value === number && name in WORDS);
  const own = WORDS[named?.[0] ?? errorCode(error)]?.[process.platform === "darwin" ? 0 : 1];
  if (own !== undefined) return own;
  const words = number === null ? undefined : getSystemErrorMap().get(-number)?.[1];
  if (words !== undefined) return words.charAt(0).toUpperCase() + words.slice(1);
  return error instanceof Error ? error.message : String(error);
}

/** What `str(exc)` is in Python, such as "[Errno 2] No such file or directory: 'x'". */
export function describeError(error: unknown, name = pathOf(error)): string {
  const number = numberOf(error);
  if (number === null) return systemWords(error);
  return `[Errno ${number}] ${systemWords(error)}${name === null ? "" : `: ${pythonRepr(name)}`}`;
}

/** An error that nobody has expected, for stderr: what it is and where it comes from. */
export function traceOf(error: unknown): string {
  return String(error instanceof Error ? error.stack : error);
}

/** The number of an error in this system, or null. Node has it below 0. */
function numberOf(error: unknown): number | null {
  const number = error instanceof Object && "errno" in error ? error.errno : null;
  return typeof number === "number" && number < 0 ? -number : null;
}

function pathOf(error: unknown): string | null {
  return error instanceof Object && "path" in error && typeof error.path === "string" ? error.path : null;
}

/** Why paihuo does not start, in one line for the one who has started it. */
export class StartError extends Error {
  override readonly name = "StartError";
}

/** The Mac and Linux part of paihuo does not even begin elsewhere. */
export class UnsupportedSystemError extends Error {
  override readonly name = "UnsupportedSystemError";
}

/** Everything that starts, ends or locks something calls it first: nothing pretends to work. */
export function refuseWindows(): void {
  if (process.platform === "win32") throw new UnsupportedSystemError("paihuo does not run on Windows yet");
}
