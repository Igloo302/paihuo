/**
 * One turn of a cli: target: its command from the start to the end, and what has come of it.
 *
 * The command writes into the log of its session by itself, without a detour through us. So what it
 * has said can be read while it runs, and a crash of paihuo cuts nothing off. It also takes the
 * lock of that log along: by it the next paihuo sees that an old command still runs.
 */

import { closeSync, writeFileSync } from "node:fs";

import { spentSeconds } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { describeError, errorCode, traceOf } from "../os/errors.ts";
import { openPrivate } from "../os/files.ts";
import { Float } from "../os/json.ts";
import { lockLog } from "../os/lock.ts";
import type { Agent, Agents } from "../os/process.ts";
import { firstCharacters } from "../os/text.ts";
import { outcomeOf } from "./cli-words.ts";
import type { Fields } from "./frozen.ts";
import type { Logs, Said } from "./logs.ts";
import type { Store } from "./store.ts";
import type { CliTarget, Targets } from "./targets.ts";
import type { Turn } from "./turns.ts";

const NOTHING: Said = { start: "", end: "" };
/**
 * Characters of a conclusion. A command may print one line of 100 MB, and then that would be in
 * every write of registry.json and in every list. Of an ACP turn, no more is kept at all.
 */
const RESULT_MAX = 2_000_000;

export interface RunParts {
  readonly store: Store;
  readonly logs: Logs;
  readonly targets: Targets;
  readonly agents: Agents;
  readonly clock: Clock;
  /** That of paihuo itself. */
  readonly environment: Readonly<Record<string, string | undefined>>;
  readonly say: (line: string) => void;
}

export interface Command {
  readonly target: CliTarget;
  readonly args: readonly string[];
  readonly folder: string;
  /** Whether a conversation that can go on begins with it. */
  readonly isFirst: boolean;
  /** Why there is no room for its logs: those of the last turn cannot be removed. */
  readonly fault?: { readonly error: unknown };
}

interface Ran {
  /** Null if it could not start, or did not even end after SIGKILL. */
  readonly exit: number | null;
  /** Milliseconds; null if it has never begun. */
  readonly spent: number | null;
  /** Whether it took longer than it may. */
  readonly isLate: boolean;
}

const NEVER_BEGUN: Ran = { exit: null, spent: null, isLate: false };

/** Runs the command of a turn that is recorded already. Returns what its entry has to say at the end. */
export async function runCommand(parts: RunParts, turn: Turn, command: Command): Promise<Fields> {
  const { logs, say } = parts;
  const { target, isFirst } = command;
  let ran = NEVER_BEGUN;
  let fields: Fields;
  try {
    ran = await ranCommand(parts, turn, command);
    const isRead = turn.stopped === null && !ran.isLate; // Otherwise it does not matter what it has said.
    const output = isRead ? await logs.readBoth(turn.sid) : NOTHING;
    const errors = isRead ? await logs.readBoth(turn.sid, "errors").catch(() => NOTHING) : NOTHING; // They only explain.
    fields = await outcomeOf(target, { stopped: turn.stopped, isLate: ran.isLate, exit: ran.exit }, output, errors);
  } catch (error) {
    if (errorCode(error) === "") say(traceOf(error)); // It is not the disk but a mistake of ours.
    fields = { activity: "failed", result: `FAIL log error: ${describeError(error)}` };
  }
  const { result = null } = fields;
  return {
    ...fields,
    result: typeof result === "string" ? firstCharacters(result, RESULT_MAX) : result,
    ...(isFirst && ran.spent === null ? { session: "" } : {}), // No agent has ever heard of this id.
    duration_sec: ran.spent === null ? null : new Float(spentSeconds(ran.spent)),
    process_exit_code: ran.exit,
    expired: true,
    settled: true,
  };
}

/** An error is one of its logs. */
async function ranCommand(parts: RunParts, turn: Turn, { target, args, folder, fault }: Command): Promise<Ran> {
  const { store, logs, agents, clock, say } = parts;
  const { sid } = turn;
  if (fault !== undefined) throw fault.error;
  const env = await environmentOf(parts);
  await logs.prepare();
  const lock = await lockLog(logs.output(sid));
  if (lock === null) throw new Error("another program has locked it");
  const unlock = (): Promise<void> => lock.release().catch((error: unknown) => say(describeError(error)));
  let errors: number | null = null;
  try {
    errors = openPrivate(logs.errors(sid), "append");
    if (turn.stopped !== null) return NEVER_BEGUN;
    const interrupt = target.conversation !== null; // It can go on later, and may want to save that.
    const files = { input: "none", output: lock.fd, errors } as const;
    const { agent, reason } = await agents.start({ command: target.cmd, args, folder, env, interrupt, ...files });
    if (agent === null) {
      writeFileSync(errors, reason.toWellFormed());
      return NEVER_BEGUN;
    }
    turn.begin(agent);
    const isLate = await untilExit(agent, target.timeout * 1000, clock);
    const spent = store.stopClock(sid);
    await unlock(); // What it has left behind may write on, but the next turn does not wait for that.
    return { exit: (await agent.ended).exit, spent, isLate };
  } finally {
    if (errors !== null) closeSync(errors);
    await unlock();
  }
}

/** Waits for the command itself, and ends it when its time is over. Returns whether it came to that. */
async function untilExit(agent: Agent, ms: number, clock: Clock): Promise<boolean> {
  let isLate = false;
  const callOff = clock.after(ms, () => {
    isLate = true;
    void agent.end();
  });
  await agent.exited;
  callOff();
  return isLate;
}

/** Our own environment without the tokens for others: a command may print it, and then it is in the log. */
async function environmentOf({ targets, environment }: RunParts): Promise<RunParts["environment"]> {
  const tokens = await targets.tokenNames();
  return Object.fromEntries(Object.entries(environment).filter(([name]) => !tokens.has(name)));
}
