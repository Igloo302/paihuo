/** What several tests need: vectors, folders of their own, the real Python. */

import { spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { mkdtempSync, readFileSync, realpathSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import type { TestContext } from "node:test";
import { setFlagsFromString } from "node:v8";
import { runInNewContext } from "node:vm";

/** tests/test_ts.py names the Python that it runs with. */
export const PYTHON = process.env["PYTHON"] || "python3";

/** What ts/test/vectors.py has kept of a long text. */
export interface Digest {
  readonly length: number;
  readonly sha256: string;
}
export type Short = string | Digest | null;
export type Parts = readonly (string | readonly [string, number])[];

export interface Vectors {
  readonly cuts: readonly number[];
  readonly limits: {
    readonly ACP_TURN_MAX: number;
    readonly ACP_WRITE_SEC: number;
    readonly CLI_CHILD_WAIT_SEC: number;
    readonly CLI_INTERRUPT_SEC: number;
    readonly JSON_DEPTH_MAX: number;
    readonly REMOTE_CONNECT_SEC: number;
    readonly forced_after_sec: number;
  };
  readonly texts: readonly {
    readonly name: string;
    readonly parts: Parts;
    readonly length: number;
    readonly lines: number;
    readonly joined: Short;
    readonly strip: Short;
    readonly result: Short;
    readonly one_line: Short;
    readonly conclusion: Short;
    readonly clean: Short;
    readonly repr: Short;
    readonly starts: readonly Short[];
    readonly ends: readonly Short[];
  }[];
  readonly bytes: readonly { readonly name: string; readonly base64: string; readonly text: string }[];
  readonly logs: readonly { readonly pieces: readonly string[]; readonly most: number; readonly text: string }[];
  readonly json: readonly { readonly parts: Parts; readonly dump: Short }[];
  readonly registries: readonly { readonly text: string; readonly file: string }[];
  readonly moments: readonly { readonly stamp: string; readonly seconds: number }[];
  readonly spent: readonly { readonly seconds: number; readonly said: number }[];
  readonly sids: readonly { readonly sid: string; readonly local: boolean }[];
  readonly signals: Readonly<Record<string, number>>;
}

export const VECTORS_FILE = join(import.meta.dirname, "vectors.json");
export const vectors = JSON.parse(readFileSync(VECTORS_FILE, "utf8")) as Vectors;

export function joined(parts: Parts): string {
  return parts.map((part) => (typeof part === "string" ? part : part[0].repeat(part[1]))).join("");
}

/** `text` in the form of the vector that it is compared with. */
export function like(expected: Short, text: string | null): Short {
  if (text === null || expected === null || typeof expected === "string") return text;
  const sha256 = createHash("sha256").update(Buffer.from(text, "utf16le")).digest("hex");
  let length = 0;
  for (const _ of text) length += 1;
  return { length, sha256 };
}

/** A folder that is gone after the test, however it ends. */
export function folder(t: TestContext): string {
  const path = realpathSync(mkdtempSync(join(tmpdir(), "paihuo-ts-")));
  t.after(() => remove(path));
  return path;
}

function remove(path: string): void {
  try {
    rmSync(path, { recursive: true, force: true });
  } catch {
    // Some tests take away their own rights, or have a path that is too long. Two programs for each folder take a while.
    spawnSync("chmod", ["-R", "u+rwx", path]);
    spawnSync("rm", ["-rf", path]);
  }
}

/** Runs a Python script to its end and returns what it has printed. */
export function python(script: string, ...args: string[]): string {
  const done = spawnSync(PYTHON, ["-c", script, ...args], { encoding: "utf8", timeout: 30_000 });
  if (done.status !== 0) throw new Error(`python: ${done.error ?? done.stderr}`);
  return done.stdout;
}

/** A program that the test ends, if it has not ended by itself. */
export interface Helper {
  readonly pid: number;
  /** The next line on its stdout. */
  line(): Promise<string>;
  say(line: string): void;
  /** Ends it with a signal and waits until it is gone. */
  end(signal?: NodeJS.Signals): Promise<void>;
}

export function helper(t: TestContext, command: string, args: readonly string[], env = process.env): Helper {
  const child = spawn(command, args, { stdio: ["pipe", "pipe", "inherit"], env });
  const gone = new Promise<void>((resolve) => {
    child.on("close", () => resolve());
    child.on("error", () => resolve());
  });
  let text = "";
  let wake = (): void => undefined;
  child.stdout.setEncoding("utf8").on("data", (piece: string) => {
    text += piece;
    wake();
  });
  child.stdin.on("error", () => undefined);
  let over = false;
  void gone.then(() => {
    over = true;
    wake();
  });
  const end = async (signal: NodeJS.Signals = "SIGKILL"): Promise<void> => {
    child.kill(signal);
    await gone;
  };
  t.after(() => end());
  if (child.pid === undefined) throw new Error(`cannot start ${command}`);
  return {
    pid: child.pid,
    say: (line) => void child.stdin.write(`${line}\n`),
    end,
    async line() {
      for (;;) {
        const at = text.indexOf("\n");
        if (at >= 0) {
          const line = text.slice(0, at);
          text = text.slice(at + 1);
          return line;
        }
        if (over) throw new Error(`${command} has ended: ${text}`);
        await new Promise<void>((resolve) => (wake = resolve));
      }
    },
  };
}

/** Waits until something is so, and fails if that takes too long. */
export async function until(what: string, check: () => boolean | Promise<boolean>, ms = 15_000): Promise<void> {
  const end = performance.now() + ms;
  while (!(await check())) {
    if (performance.now() > end) throw new Error(`waited in vain: ${what}`);
    await new Promise((resolve) => setTimeout(resolve, 10));
  }
}

/** Bytes that this process still needs, without what nobody can reach any more. */
export function usedMemory(): number {
  setFlagsFromString("--expose-gc");
  (runInNewContext("gc") as () => void)();
  const { heapUsed, external } = process.memoryUsage();
  return heapUsed + external;
}

/** Milliseconds that this process has worked. Unlike a clock, it does not count what others do at the same time. */
export function workedMs(): number {
  const { user, system } = process.cpuUsage();
  return (user + system) / 1000;
}

/** How long this process has worked at a stretch, at most, until `work` is done: so long nobody else got an answer. */
export async function longestMs(work: Promise<unknown>): Promise<number> {
  let [longest, before, isOver] = [0, workedMs(), false];
  const end = work.finally(() => (isOver = true));
  while (!isOver) {
    await new Promise((resolve) => setTimeout(resolve, 1));
    const now = workedMs();
    longest = Math.max(longest, now - before);
    before = now;
  }
  await end;
  return longest;
}
