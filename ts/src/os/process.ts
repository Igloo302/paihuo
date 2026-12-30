/**
 * Starts agents, and ends them with everything that they have started.
 *
 * An agent gets a session and a process group of its own. A signal goes to the whole group, and
 * only as long as the group is surely ours: a number that is free again may belong to somebody
 * else. How a command ends is told once, after its output has been read.
 */

import { spawn } from "node:child_process";
import type { ChildProcess, SpawnOptions } from "node:child_process";
import { once } from "node:events";
import { access, constants as rights } from "node:fs/promises";
import { constants } from "node:os";
import type { Readable, Writable } from "node:stream";

import { sleep, systemClock, within } from "./clock.ts";
import type { Clock } from "./clock.ts";
import { describeError, errorCode, refuseWindows } from "./errors.ts";
import { CHILD_WAIT_MS, Output } from "./output.ts";
import type { Reader } from "./output.ts";

export const INTERRUPT_MS = 3000;
export const TERMINATE_MS = 2000;
const KILL_MS = 2000;
export const WRITE_MS = 30_000;
const LAST_WORDS_MS = 3000;
const LOOK_MS = 20;
const WATCH_MS = 100;
// These come from paihuo itself, before there is a process. They say nothing about the command.
const OURS = ["EAGAIN", "EMFILE", "ENFILE", "ENOMEM"];

export interface AgentCommand {
  /** A path, or a name that is looked for in the PATH of `env`. */
  readonly command: string;
  readonly args: readonly string[];
  readonly folder: string;
  /** All of it: nothing of our own environment is added. For SHLVL see environment(). */
  readonly env: Readonly<Record<string, string | undefined>>;
  /**
   * "open" is for write(). With "none" the agent reads the end at once. What we write and read
   * goes through sockets: on Linux an agent cannot open them by a path such as /dev/stderr.
   */
  readonly input: "none" | "open" | { readonly text: string };
  /** A descriptor that is open for writing, or who takes what comes. */
  readonly output: number | Reader;
  readonly errors: number | Reader;
  /** An open file with a lock that has to last as long as the agent. It gets no other of ours. */
  readonly holds?: number;
  /** Ask it with SIGINT first, as with Ctrl-C: it can go on later and may want to save that. */
  readonly interrupt?: boolean;
}

export interface AgentEnd {
  /** Below 0 for a signal. Null if it did not even end after SIGKILL. */
  readonly exit: number | null;
  /** Why a reader could not take the output. Then the agent was ended. */
  readonly fault: Error | null;
  /** Whether a program that the command has left behind still held its output open. */
  readonly cutOff: boolean;
}

/** What it took: nothing, a signal that asks, or SIGKILL. "stuck": not even that has helped. */
export type HowEnded = "itself" | "asked" | "forced" | "stuck";
export type Started =
  | { readonly agent: Agent; readonly reason: null }
  | { readonly agent: null; readonly reason: string };

/** "closed": the agent reads no more. "stuck": it did not read in time, and now it cannot. */
export class InputError extends Error {
  override readonly name = "InputError";
  readonly why: "closed" | "stuck";

  constructor(why: "closed" | "stuck") {
    super(why === "closed" ? "the agent takes no more input" : "the agent is not reading its input");
    this.why = why;
  }
}

/**
 * The exit of a process as registry.json and SPEC.md have it. For the few signals that Node has
 * no name for, such as SIGEMT and those of real time, it says 0, and nothing tells them apart.
 */
export function exitNumber(code: number | null, signal: NodeJS.Signals | null): number {
  return signal === null ? (code ?? 0) : -constants.signals[signal];
}

/** All agents of this paihuo. */
export class Agents {
  readonly #clock: Clock;
  #running: readonly Agent[] = [];
  #stopping = false;

  constructor(clock: Clock = systemClock) {
    this.#clock = clock;
  }

  /** Starts an agent. A command that cannot start is no error but an answer, with the reason. */
  async start(command: AgentCommand): Promise<Started> {
    refuseWindows();
    if (this.#stopping) return { agent: null, reason: "paihuo is stopping" };
    let child: ChildProcess;
    try {
      child = spawn(command.command, command.args, options(command));
      if (child.pid === undefined) throw (await once(child, "error"))[0];
    } catch (error) {
      return { agent: null, reason: await whyNot(command, error) };
    }
    const agent = new Agent(child, child.pid, command, this.#clock);
    this.#running = [...this.#running, agent];
    void agent.ended.then(() => (this.#running = this.#running.filter((other) => other !== agent)));
    return { agent, reason: null };
  }

  /** For the end of the server: ends all agents side by side, and starts no more. */
  async endAll(): Promise<void> {
    this.#stopping = true;
    const end = async (agent: Agent): Promise<void> => {
      await agent.end();
      // For who writes down how it has ended. One that never does must not hold up the rest.
      await within(this.#clock, LAST_WORDS_MS, agent.ended);
    };
    await Promise.all(this.#running.map(end));
  }
}

function options(command: AgentCommand): SpawnOptions {
  const into = (sink: number | Reader): number | "pipe" => (typeof sink === "number" ? sink : "pipe");
  const held = command.holds === undefined ? [] : [command.holds];
  const input = command.input === "none" ? "ignore" : "pipe";
  const stdio = [input, into(command.output), into(command.errors), ...held] as const;
  return { cwd: command.folder, env: environment(command), stdio: [...stdio], detached: true };
}

/**
 * bash takes a socket as its input for a login from another computer, and then `bash -c` reads
 * ~/.bashrc: aliases, and words before the first message. It does so only as the first shell.
 */
function environment({ env, input }: AgentCommand): AgentCommand["env"] {
  return input === "none" || Number(env["SHLVL"]) >= 1 ? env : { ...env, SHLVL: "1" };
}

/** The words of Python for it. They stand in the log of the task, after "FAIL cannot start". */
async function whyNot(command: AgentCommand, error: unknown): Promise<string> {
  const texts = [command.command, command.folder, ...command.args, ...Object.entries(command.env).flat()];
  if (texts.some((text) => text?.includes("\0"))) return "embedded null byte";
  try {
    await access(`${command.folder}/.`, rights.X_OK);
  } catch (missing) {
    return describeError(missing, command.folder); // Node would name the command for that too.
  }
  return describeError(error, OURS.includes(errorCode(error)) ? null : command.command);
}

/** An agent that has been started. */
export class Agent {
  readonly pid: number;
  /** The exit of the command itself, as soon as it is over. */
  readonly exited: Promise<number | null>;
  /** The same after all that it has written was read, or after a moment if there is no end. */
  readonly ended: Promise<AgentEnd>;
  /**
   * When all of its output was taken: an agent that has closed it says no more, but may go on for
   * long. If the output is a file, nobody can tell, and it is the exit.
   */
  readonly outputEnded: Promise<void>;
  /** Ends the command and nothing else, at once. What it has started goes on. */
  readonly kill: () => void;
  readonly #clock: Clock;
  readonly #stdin: Writable | null;
  readonly #outputs: readonly Output[];
  readonly #intoFile: boolean;
  readonly #interrupt: boolean;
  readonly #setExit: (exit: number | null) => void;
  #over = false; // The command itself. Others of its group may go on.
  #gone = false; // The whole group. From then on its number may belong to somebody else.
  #ending: Promise<HowEnded> | null = null;
  #isEnding = false;

  constructor(child: ChildProcess, pid: number, command: AgentCommand, clock: Clock) {
    // A signal to the group 1 would go to everybody, and one to 0 or our own to ourselves.
    if (pid <= 1 || pid === process.pid || pid === process.ppid) throw new RangeError(`${pid} is no agent`);
    this.pid = pid;
    this.kill = () => void child.kill("SIGKILL");
    this.#clock = clock;
    this.#interrupt = command.interrupt === true;
    this.#intoFile = [command.output, command.errors].some((sink) => typeof sink === "number");
    const { promise, resolve } = Promise.withResolvers<number | null>();
    this.exited = promise;
    this.#setExit = resolve;
    child.on("exit", (code, signal) => {
      this.#over = true;
      this.#watch();
      resolve(exitNumber(code, signal));
    });
    this.#stdin = child.stdin;
    // An agent may end without reading everything. write() tells who has to know.
    this.#stdin?.on("error", () => undefined);
    if (typeof command.input === "object") this.#stdin?.end(command.input.text);
    const output = this.#read(child.stdout, command.output);
    this.#outputs = [...output, ...this.#read(child.stderr, command.errors)];
    this.outputEnded = output[0]?.ended ?? promise.then(() => undefined);
    this.ended = this.#tellEnd();
  }

  #read(stream: Readable | null, sink: number | Reader): Output[] {
    if (stream === null || typeof sink === "number") return [];
    return [new Output(stream, sink, () => void this.end())];
  }

  /**
   * Writes to the open input. Done when the agent, or the pipe to it, has taken all of it.
   * After "stuck" the input is closed: what comes next would follow half of a message.
   */
  async write(text: string | Uint8Array, ms = WRITE_MS): Promise<void> {
    const stdin = this.#stdin;
    if (stdin === null || !stdin.writable) throw new InputError("closed");
    const { promise, resolve, reject } = Promise.withResolvers<void>();
    const cancel = this.#clock.after(ms, () => {
      reject(new InputError("stuck"));
      stdin.destroy();
    });
    stdin.write(text, (error) => (error ? reject(new InputError("closed")) : resolve()));
    await promise.finally(cancel);
  }

  closeInput(): void {
    this.#stdin?.end();
  }

  /** Ends the whole group, also what is left of it after the command. Twice is like once. */
  end(): Promise<HowEnded> {
    if (this.#ending === null) {
      this.#isEnding = true;
      this.#ending = this.#end().finally(() => (this.#isEnding = false));
    }
    return this.#ending;
  }

  async #end(): Promise<HowEnded> {
    if (await this.#isEmpty(0)) return "itself";
    // Wait for all: the command may be a wrapper that ends before the agent.
    if (this.#interrupt && this.#signal("SIGINT")) await this.#isEmpty(INTERRUPT_MS);
    this.#signal("SIGTERM");
    if (await this.#isEmpty(TERMINATE_MS)) return "asked";
    this.#signal("SIGKILL");
    // In a container the dead may stay in the group, because nobody collects them.
    if ((await this.#isEmpty(KILL_MS)) || this.#over) return "forced";
    this.#setExit(null); // It hangs in the system. Nobody waits for it any longer.
    return "stuck";
  }

  async #tellEnd(): Promise<AgentEnd> {
    const exit = await this.exited;
    const isEnding = (): boolean => this.#isEnding;
    const left = await Promise.all(this.#outputs.map((output) => output.finish(this.#clock, isEnding)));
    // Into a file, the children of the command may still write their last lines.
    if (this.#intoFile) await this.#isEmpty(CHILD_WAIT_MS);
    await this.#ending;
    this.#stdin?.destroy();
    const fault = this.#outputs.map((output) => output.fault).find((found) => found !== null) ?? null;
    return { exit, fault, cutOff: left.includes(true) };
  }

  /** Waits until the command and all others of its group are gone. False if that takes longer. */
  async #isEmpty(ms: number): Promise<boolean> {
    const end = this.#clock.now() + ms;
    while (!this.#over || this.#signal(0)) {
      if (this.#clock.now() >= end) return false;
      await sleep(this.#clock, LOOK_MS);
    }
    return true;
  }

  /** Sends a signal to the group, 0 only to look. False if nobody is there. */
  #signal(signal: NodeJS.Signals | 0): boolean {
    if (this.#gone) return false;
    try {
      process.kill(-this.pid, signal);
      return true;
    } catch {
      // While the command or another of the group is there, nobody else can get its number.
      this.#gone = this.#over;
      return false;
    }
  }

  /** Notices the moment when the group gets empty, however long it lives after the command. */
  #watch(): void {
    if (!this.#signal(0)) return;
    const timer = setInterval(() => {
      if (!this.#signal(0)) clearInterval(timer);
    }, WATCH_MS);
    timer.unref();
  }
}
