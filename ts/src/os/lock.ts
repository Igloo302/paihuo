/**
 * The locks that keep two servers out of one folder and two turns out of one log.
 *
 * They are those of the Python version (flock), so old and new exclude each other. Node has no
 * call for them: on a Mac open() can take one, on Linux the program `flock` does it on a file that
 * we have open. The lock belongs to the open file: it goes with the last process that has it open,
 * or as soon as one of them gives it back.
 *
 * No agent inherits one, but for a command that gets a locked log as its output: it keeps that
 * lock if paihuo dies before it, and so the next paihuo knows that it still runs.
 */

import { spawn } from "node:child_process";
import { closeSync, constants, openSync } from "node:fs";
import { join, resolve } from "node:path";

import { systemClock } from "./clock.ts";
import { errorCode, refuseWindows, unlessGone } from "./errors.ts";
import { exitNumber } from "./process.ts";
import { Queue } from "./queue.ts";
import { oneLine } from "./text.ts";

const { O_APPEND, O_CREAT, O_NOFOLLOW, O_NONBLOCK, O_RDONLY, O_WRONLY } = constants;
const O_SHLOCK = 0x10; // From sys/fcntl.h of macOS; Node does not name them.
const O_EXLOCK = 0x20;
const OWNER_ONLY = 0o600;
const TOOL_MS = 10_000;
// flock(3, LOCK_UN), for which a Mac has no program of its own. But it has perl.
const MAC_UNLOCK = ["/usr/bin/perl", "open(F, '>&=3') && flock(F, 8) or die $!"] as const;
// Who only looks has the lock for a moment. A turn that begins just then must not take that for a
// command that runs.
const asked = new Queue();

/** "open", or where `flock` may be: the first that is there counts. */
export type LockWay = "open" | readonly string[];
export const SYSTEM_WAY: LockWay =
  process.platform === "darwin" ? "open" : ["/usr/bin/flock", "/bin/flock", "flock"];

export class LockError extends Error {
  override readonly name = "LockError";
}

export interface Lock {
  /** The open file. As the output of a command, it takes the lock along. */
  readonly fd: number;
  /**
   * Gives the lock back and closes the file. To close it is not enough: a program that a command
   * has left behind may have it open too, and the next turn must not wait for that one.
   */
  release(): Promise<void>;
}

/** Keeps a second paihuo out of a folder, of the old version too, until this process ends. */
export async function lockFolder(folder: string, way = SYSTEM_WAY): Promise<Lock> {
  const path = join(folder, "paihuo.lock");
  try {
    // An old file stays as it is: a new one in its place would have a lock of its own.
    const fd = await openLocked(path, O_WRONLY | O_CREAT | O_NOFOLLOW, "-x", way);
    if (fd !== null) return lockOf(fd, way);
  } catch (error) {
    if (errorCode(error) !== "ELOOP") throw error;
    throw new LockError(`cannot lock: ${path} is a link`);
  }
  throw new LockError(`another paihuo is already running in ${folder}`);
}

/** Opens a log to append to it, with its lock. Null if a command has it: it does not wait. */
export async function lockLog(path: string, way = SYSTEM_WAY): Promise<Lock | null> {
  const flags = O_WRONLY | O_CREAT | O_APPEND | O_NOFOLLOW;
  const fd = await asked.run(resolve(path), () => openLocked(path, flags, "-x", way));
  return fd === null ? null : lockOf(fd, way);
}

/** Whether somebody has the lock of a file, such as a command from before a restart. */
export async function isLocked(path: string, way = SYSTEM_WAY): Promise<boolean> {
  const look = async (): Promise<boolean> => {
    const fd = await openLocked(path, O_RDONLY, "-s", way);
    if (fd !== null) closeSync(fd);
    return fd === null;
  };
  return (await unlessGone(asked.run(resolve(path), look))) ?? false;
}

function lockOf(fd: number, way: LockWay): Lock {
  let released = false;
  const release = async (): Promise<void> => {
    if (released) return;
    released = true;
    try {
      if (way === "open") await unlockOnMac(fd);
      else await flock(way, "-u", fd);
    } finally {
      closeSync(fd);
    }
  };
  return { fd, release };
}

/** An open file with a lock (-x for one, -s for many readers), or null if it is taken. */
async function openLocked(path: string, flags: number, kind: "-x" | "-s", way: LockWay): Promise<number | null> {
  refuseWindows();
  if (way === "open") {
    const lock = kind === "-x" ? O_EXLOCK : O_SHLOCK;
    try {
      return openSync(path, flags | O_NONBLOCK | lock, OWNER_ONLY);
    } catch (error) {
      if (errorCode(error) === "EAGAIN") return null;
      throw error;
    }
  }
  const fd = openSync(path, flags | O_NONBLOCK, OWNER_ONLY);
  let locked = false;
  try {
    locked = await flock(way, kind, fd);
  } finally {
    if (!locked) closeSync(fd);
  }
  return locked ? fd : null;
}

/** Lets `flock` lock or unlock a file that we have open. False if somebody else has the lock. */
async function flock(programs: readonly string[], kind: "-x" | "-s" | "-u", fd: number): Promise<boolean> {
  for (const program of programs) {
    const done = await run(program, [kind, "-n", "3"], fd);
    if (done === null) continue;
    if (done.exit === 0) return true;
    if (done.exit === 1) return false;
    throw new LockError(`cannot lock: flock: ${done.said || "no answer"} (exit ${done.exit})`);
  }
  throw new LockError("cannot lock: the program flock is missing (it is part of util-linux)");
}

/** Without the program the lock stays with those who still have the file open. */
async function unlockOnMac(fd: number): Promise<void> {
  const [program, script] = MAC_UNLOCK;
  const done = await run(program, ["-e", script], fd);
  if (done === null || done.exit === 0) return;
  throw new LockError(`cannot unlock: perl: ${done.said || "no answer"} (exit ${done.exit})`);
}

/** Runs a program that gets our file as its descriptor 3. Null if there is no such program. */
function run(program: string, args: readonly string[], fd: number): Promise<{ exit: number; said: string } | null> {
  return new Promise((resolve, reject) => {
    // Nothing else of our environment: PERL5OPT, for one, may stand for anything.
    const env = { PATH: process.env["PATH"] };
    const child = spawn(program, args, { stdio: ["ignore", "ignore", "pipe", fd], env });
    // Not the option `timeout` of spawn(): that goes on if there is no such program.
    const cancel = systemClock.after(TOOL_MS, () => child.kill("SIGKILL"));
    let said = "";
    child.stderr?.setEncoding("utf8").on("data", (piece: string) => (said += piece));
    child.on("error", (error) => {
      cancel();
      if (["ENOENT", "EACCES"].includes(errorCode(error))) resolve(null);
      else reject(error);
    });
    child.on("close", (code, signal) => {
      cancel();
      resolve({ exit: exitNumber(code, signal), said: oneLine(said) });
    });
  });
}
