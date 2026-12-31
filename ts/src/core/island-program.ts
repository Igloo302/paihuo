/**
 * The command of Vibe Island: it gets a question, says something in JSON, and ends.
 *
 * It only passes the question on to the app. If that is closed, the command fails, and then the
 * list of the programs that run tells more. Not before: perhaps the command can open the app itself.
 */

import { stat } from "node:fs/promises";

import { within } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { keepFirst } from "../os/output.ts";
import { expandUser } from "../os/paths.ts";
import type { Agent, Agents } from "../os/process.ts";
import { firstCharacters, logText } from "../os/text.ts";
import { agentVariables } from "./agent-variables.ts";
import type { VariablesParts } from "./agent-variables.ts";
import { WORDS_MAX } from "./answer.ts";
import { isAppClosed } from "./island-words.ts";

const LIMIT_SEC = 60;
/** Bytes. A longer answer is cut off, as a line of an agent is refused. */
const ANSWER_MAX = 16_000_000;
/** The same as a shell and `timeout` have them. */
export const NOT_STARTED = 127;
const TOO_LATE = 124;
/** So long a command may go on after the end of paihuo has begun: it may just hand over a task. */
const LAST_MS = 3000;

export interface Said {
  /** Below 0 for a signal. */
  readonly exit: number;
  readonly stdout: string;
  readonly stderr: string;
  /** It took too long and was ended. What it has said may stop anywhere. */
  readonly isLate: boolean;
}

export interface Limits {
  readonly seconds?: number;
  /**
   * Whether what a command has started goes with it if it has to be ended. That is only for
   * questions that anybody may ask again and again: else it may be what the user wants to keep.
   */
  readonly leavesNothing?: boolean;
}

export interface IslandCommand {
  isThere(): Promise<boolean>;
  /** Null if paihuo ends before it has answered. */
  ask(words: readonly string[], limits?: Limits): Promise<Said | null>;
  /** After it has failed: whether that is because the app is not open. False if nobody can tell. */
  isAppClosed(): Promise<boolean>;
  /** Asks nothing more, and ends the commands that still run after a moment. */
  end(): Promise<void>;
}

export interface ProgramParts extends VariablesParts {
  /** Of the user. */
  readonly home: string;
  /** Of paihuo, in which it runs. */
  readonly folder: string;
  readonly agents: Agents;
  readonly clock: Clock;
  /** The paths of all programs that run, one in each line. */
  readonly running: () => Promise<string>;
}

export class IslandProgram implements IslandCommand {
  readonly #parts: ProgramParts;
  readonly #path: string;
  /** The commands that run, and what ends each of them if it takes too long. */
  readonly #asked = new Map<Agent, () => void>();
  #isClosed = false;
  /** What runs then does not end by itself. */
  #isCutOff = false;

  constructor(parts: ProgramParts) {
    this.#parts = parts;
    this.#path = expandUser("~/.vibe-island/bin/island", parts.home);
  }

  isThere(): Promise<boolean> {
    return stat(this.#path).then(() => true, () => false);
  }

  async ask(words: readonly string[], { seconds = LIMIT_SEC, leavesNothing = false }: Limits = {}): Promise<Said | null> {
    const { folder, agents, clock } = this.#parts;
    const env = await agentVariables(this.#parts);
    if (this.#isClosed) return null;
    const [output, errors] = [keepFirst(ANSWER_MAX), keepFirst(4 * WORDS_MAX)]; // A character has up to four bytes.
    const { agent, reason } = await agents.start({
      ...{ command: this.#path, args: ["--json", ...words], folder, env },
      ...{ input: "none", output: output.read, errors: errors.read },
    });
    if (agent === null) return { exit: NOT_STARTED, stdout: "", stderr: firstCharacters(reason, WORDS_MAX), isLate: false };
    const stop = (): void => (leavesNothing ? void agent.end() : agent.kill());
    this.#asked.set(agent, stop);
    void agent.ended.then(() => this.#asked.delete(agent)); // Before anybody else hears of it.
    const end = await within(clock, seconds * 1000, agent.ended);
    const [stdout, stderr] = [output.kept().bytes, errors.kept().bytes];
    if (end === undefined) {
      stop();
      const words = firstCharacters(stderr.toString("utf8"), WORDS_MAX) || `island timed out after ${seconds}s`;
      return { exit: TOO_LATE, stdout: stdout.toString("utf8"), stderr: words, isLate: true };
    }
    if (end.exit === null || (this.#isCutOff && end.exit !== 0)) return null;
    return { exit: end.exit, stdout: logText(stdout), stderr: firstCharacters(logText(stderr), WORDS_MAX), isLate: false };
  }

  async isAppClosed(): Promise<boolean> {
    return (await this.isThere()) && isAppClosed(await this.#parts.running());
  }

  async end(): Promise<void> {
    this.#isClosed = true;
    await this.#untilNoneRuns();
    this.#isCutOff = true;
    for (const stop of this.#asked.values()) stop();
    await this.#untilNoneRuns(); // Whoever ends all agents after this would also end what they have started.
  }

  async #untilNoneRuns(): Promise<void> {
    const ends = [...this.#asked.keys()].map(({ ended }) => ended);
    await within(this.#parts.clock, LAST_MS, Promise.all(ends));
  }
}
