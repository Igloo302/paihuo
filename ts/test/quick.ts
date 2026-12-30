/** Starts the Python programs of this repository in a fifth of the processor time: see tests/quick.py, which does it. */

import { spawn } from "node:child_process";
import { constants } from "node:os";
import { join } from "node:path";
import { Socket } from "node:net";

import { PYTHON } from "./help.ts";

export interface Quick {
  /** The script and its arguments. */
  readonly args: readonly string[];
  readonly cwd: string;
  /** All that it gets. LANG, LC_* and PYTHON* would come too late: see begin(). */
  readonly env: Readonly<Record<string, string>>;
  /** Files for stdout and stderr; they may be the same one. */
  readonly out: string;
  readonly err: string;
}

export interface Fork {
  readonly pid: Promise<number>;
  /** The exit code, or the name of the signal that has ended it. */
  readonly over: Promise<number | string>;
}

/** Null if the process that forks itself has ended. */
type Hear = (answer: { readonly pid?: number; readonly code?: number } | null) => void;
interface Forks {
  ask(request: Quick, hear: Hear): void;
}

let forks: Forks | null = null;

/** The process that forks itself. It ends with this one, and does not keep this one from its end. */
function begin(): Forks {
  const none = { PATH: process.env["PATH"] ?? "", PYTHONPYCACHEPREFIX: process.env["PYTHONPYCACHEPREFIX"] ?? "" };
  const child = spawn(PYTHON, [join(import.meta.dirname, "../../tests/quick.py")], { stdio: ["pipe", "pipe", "inherit"], env: none });
  const pipes = [child.stdin, child.stdout].filter((pipe) => pipe instanceof Socket);
  child.unref();
  pipes.forEach((pipe) => pipe.unref());
  const waiting = new Map<number, Hear>();
  child.stdin.on("error", () => undefined);
  child.on("exit", () => {
    waiting.forEach((hear) => hear(null));
    waiting.clear();
    forks = null;
  });
  let [count, text] = [0, ""];
  child.stdout.setEncoding("utf8").on("data", (piece: string) => {
    const lines = (text + piece).split("\n");
    text = lines.pop() ?? "";
    for (const line of lines) {
      const { id, ...answer } = JSON.parse(line) as { readonly id: number; readonly code?: number };
      waiting.get(id)?.(answer);
      if (answer.code !== undefined) waiting.delete(id);
    }
    if (waiting.size === 0) pipes.forEach((pipe) => pipe.unref());
  });
  return {
    ask({ args, cwd, env, out, err }, hear) {
      const id = (count += 1);
      waiting.set(id, hear);
      pipes.forEach((pipe) => pipe.ref());
      child.stdin.write(`${JSON.stringify({ id, args, cwd, env, files: [null, out, err] })}\n`);
    },
  };
}

/** A signal has a number below 0. */
function nameOf(code: number): number | string {
  const [name = code] = Object.entries(constants.signals).find(([, number]) => number === -code) ?? [];
  return code < 0 ? name : code;
}

export function fork(request: Quick): Fork {
  forks ??= begin();
  const [begun, ended] = [Promise.withResolvers<number>(), Promise.withResolvers<number | string>()];
  forks.ask(request, (answer) => {
    if (answer === null) [begun, ended].forEach(({ reject }) => reject(new Error("tests/quick.py has ended")));
    else if (answer.pid !== undefined) begun.resolve(answer.pid);
    else if (answer.code !== undefined) ended.resolve(nameOf(answer.code));
  });
  begun.promise.catch(() => undefined); // Not everybody asks for it.
  return { pid: begun.promise, over: ended.promise };
}
