/** Ends a session for good: it leaves the lists and takes no message any more. Its log stays. */

import { describeError } from "../os/errors.ts";
import { isJsonObject, isTruthy } from "../os/json.ts";
import type { Queue } from "../os/queue.ts";
import { refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { RUNS_ON } from "./cli.ts";
import { withFields } from "./frozen.ts";
import type { Entry, Fields } from "./frozen.ts";
import type { Logs } from "./logs.ts";
import { isKind } from "./session.ts";
import type { Store } from "./store.ts";

const NOT_SURE = "[paihuo: the remote agent did not confirm that it stopped]";

/** What those have in common who run the agents of one kind. */
export interface Runner {
  /** Whether a session has a process here, or is about to. */
  runs(sid: string): boolean;
  /** Ends it, and waits until that is recorded. False if there is none. */
  end(sid: string): Promise<boolean>;
  /** Whether one that an earlier paihuo has started is still there. */
  runsOn(sid: string, entry: Entry | undefined): Promise<boolean>;
}

export interface ArchiveParts {
  readonly store: Store;
  readonly logs: Logs;
  readonly acp: Runner;
  readonly cli: Runner;
  readonly queue: Queue;
  readonly say: (line: string) => void;
}

/** Ends the turn of a session of ours if one runs. `sid` has to be the full one. */
export async function archive(parts: ArchiveParts, sid: string): Promise<Answer> {
  const { store, queue } = parts;
  const runner = isKind(store.get(sid), "acp") ? parts.acp : parts.cli;
  if (runner.runs(sid)) {
    // No message from now on. If the disk does not take it, the agent has to end all the same,
    // and the last change tells of it.
    await queue.run(sid, () => store.record(sid, "archive", { archived: true })).catch(() => undefined);
  }
  const hasEnded = await runner.end(sid);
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
  const isLeft = !hasEnded && (await runner.runsOn(sid, entry));
  return { status: 200, body: isLeft ? { ...done, note: RUNS_ON } : done };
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
