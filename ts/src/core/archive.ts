/** Ends a session for good: it leaves the lists and takes no message any more. Its log stays. */

import { sleep } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { describeError } from "../os/errors.ts";
import { isJsonObject, isTruthy, pythonStr } from "../os/json.ts";
import { isLocked } from "../os/lock.ts";
import type { Queue } from "../os/queue.ts";
import { refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { withFields } from "./frozen.ts";
import type { Entry, Fields } from "./frozen.ts";
import type { Logs } from "./logs.ts";
import { isKind } from "./session.ts";
import type { Store } from "./store.ts";
import type { Targets } from "./targets.ts";

const LEAVE_MS = 10_000;
const LOOK_MS = 200; // On Linux each look starts a program.
const RUNS_ON = "the command still runs since before paihuo restarted; it cannot be stopped here";
const NOT_SURE = "[paihuo: the remote agent did not confirm that it stopped]";

export interface ArchiveParts {
  readonly store: Store;
  readonly logs: Logs;
  readonly targets: Targets;
  readonly queue: Queue;
  readonly clock: Clock;
  readonly say: (line: string) => void;
}

/** For a session of ours that does not run: nothing can run yet. `sid` has to be the full one. */
export async function archive(parts: ArchiveParts, sid: string): Promise<Answer> {
  const { store, queue } = parts;
  const entry = await queue.run(sid, async () => {
    const before = store.get(sid);
    // The clean-up has come before it, or is deleting its logs. A new line in one would stay for ever.
    if (before === undefined || isTruthy(before.get("removed"))) return undefined;
    const after = await store.record(sid, "archive", archived(before));
    if (after?.get("remote") !== before.get("remote")) await noteQuestion(parts, sid);
    return after;
  });
  if (entry === undefined) return refusal(404, "sid not found");
  const done = { exit_code: 0, stdout: "", stderr: "" };
  return { status: 200, body: (await runsOn(parts, sid, entry)) ? { ...done, note: RUNS_ON } : done };
}

function archived(entry: Entry): Fields {
  if (!isKind(entry, "a2a")) return { archived: true, expired: true };
  const ended = entry.get("activity") === "failed" ? {} : { activity: "done" };
  const remote = entry.get("remote");
  // A question of the remote agent is withdrawn. It cannot be told that yet.
  const closed = isJsonObject(remote) && isTruthy(remote.get("open")) ? { remote: withFields(remote, { open: false }) } : {};
  return { archived: true, attention: "", expired: true, ...ended, ...closed };
}

/** Says in the log that the remote agent may still wait for an answer. */
async function noteQuestion({ logs, say }: ArchiveParts, sid: string): Promise<void> {
  try {
    await logs.addLastLine(sid, NOT_SURE);
  } catch (error) {
    say(`cannot write a log: ${describeError(error)}`);
  }
}

/**
 * Whether a command that an earlier paihuo has started is still there: it has the lock of a log.
 * One that cannot go on with its conversation answers as it always did.
 */
async function runsOn(parts: ArchiveParts, sid: string, entry: Entry): Promise<boolean> {
  const { logs, clock } = parts;
  if (isKind(entry, "acp") && isTruthy(entry.get("session"))) {
    // It should end when paihuo has crashed, but may need a moment for that.
    const end = clock.now() + LEAVE_MS;
    while (await isLocked(logs.errors(sid))) {
      if (clock.now() >= end) return true;
      await sleep(clock, LOOK_MS);
    }
  }
  return isKind(entry, "cli") && (await canGoOn(parts, entry)) && (await isLocked(logs.output(sid)));
}

async function canGoOn({ targets }: ArchiveParts, entry: Entry): Promise<boolean> {
  const name = pythonStr(entry.get("target") ?? null).slice("cli:".length);
  return (await targets.cli()).find((target) => target.name === name)?.conversation != null;
}
