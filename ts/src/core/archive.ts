/** Ends a session for good: it leaves the lists and takes no message any more. Its log stays. */

import { isTruthy } from "../os/json.ts";
import type { Queue } from "../os/queue.ts";
import { withoutQuestion } from "./a2a.ts";
import type { A2a } from "./a2a.ts";
import { refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { RUNS_ON } from "./cli.ts";
import type { Entry, Fields } from "./frozen.ts";
import { isKind } from "./session.ts";
import type { Store } from "./store.ts";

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
  readonly acp: Runner;
  readonly cli: Runner;
  readonly a2a: Runner & Pick<A2a, "withdraw">;
  readonly queue: Queue;
}

/** Ends the turn of a session of ours if one runs. `sid` has to be the full one. */
export async function archive(parts: ArchiveParts, sid: string): Promise<Answer> {
  const { store, queue } = parts;
  const runner = isKind(store.get(sid), "acp") ? parts.acp : isKind(store.get(sid), "a2a") ? parts.a2a : parts.cli;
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
    await store.record(sid, "archive", archived(before));
    return before;
  });
  if (entry === undefined) return refusal(404, "sid not found");
  if (isKind(entry, "a2a")) await parts.a2a.withdraw(sid, entry); // Nobody will answer a question of the agent.
  const done = { exit_code: 0, stdout: "", stderr: "" };
  const isLeft = !hasEnded && (await runner.runsOn(sid, entry));
  return { status: 200, body: isLeft ? { ...done, note: RUNS_ON } : done };
}

function archived(entry: Entry): Fields {
  if (!isKind(entry, "a2a")) return { archived: true, expired: true };
  const ended = entry.get("activity") === "failed" ? {} : { activity: "done" };
  return { archived: true, attention: "", expired: true, ...ended, ...withoutQuestion(entry) };
}
