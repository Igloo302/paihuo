/**
 * All batches of this paihuo, by their labels.
 *
 * They are in memory only. After a restart, or when many others have come after it, a label stands
 * for the sessions that were started with it, like that of single tasks.
 */

import { unlessEnded, within } from "../os/clock.ts";
import { traceOf } from "../os/errors.ts";
import { STOPPING, refusal } from "./answer.ts";
import type { Answer, Caller } from "./answer.ts";
import { Batch } from "./batch.ts";
import type { BatchParts, BatchTask } from "./batch.ts";
import { isOnNode } from "./session.ts";
import { countsOf, isRowOver, summaryOf, turnsStillRunning } from "./summary.ts";
import type { WaitRow } from "./summary.ts";
import { untilOver } from "./until-over.ts";
import { wait } from "./wait.ts";
import type { WaitParts, WaitQuestion } from "./wait.ts";

/** So many are remembered. */
const KEPT_MAX = 64;
/** So many that are not over there may be. */
const ACTIVE_MAX = 16;
/** paihuo itself. It does not leave. */
const NOBODY: Caller = { hop: false, may: "all", gone: new AbortController().signal };

export interface BatchQuestion {
  /** The label of the batch. Without one it gets a new one. */
  readonly run: string | null;
  readonly tasks: readonly BatchTask[];
  /** So many tasks may run at the same time. */
  readonly most: number;
  /** Seconds to wait for the end of all; null for an answer at once. */
  readonly timeout: number | null;
  /** With `wait`, also return when a row has `attention` during the turn. */
  readonly attention?: boolean;
}

export class Batches {
  /** The oldest first. */
  readonly #kept = new Map<string, Batch>();
  #isEnding = false;

  get(run: string): Batch | undefined {
    return this.#kept.get(run);
  }

  /** Begins a batch, or says why not. */
  begin(parts: BatchParts, { run: named, tasks, most }: BatchQuestion, hop = false): Batch | Answer {
    if (this.#isEnding) return STOPPING;
    const over = [...this.#kept.values()].filter(({ isOver }) => isOver);
    const surplus = Math.max(0, this.#kept.size + 1 - KEPT_MAX);
    for (const { run } of over.slice(0, surplus)) this.#kept.delete(run);
    const active = [...this.#kept.values()].filter(({ isOver }) => !isOver);
    if (active.length >= ACTIVE_MAX) return refusal(429, "fanout concurrency limit");
    const run = named ?? `run-${crypto.randomUUID().replaceAll("-", "").slice(0, 12)}`;
    // Between this look and the end of begin() nothing else can happen: of two alike the second one is refused.
    if (this.#kept.has(run) || parts.store.run(run).length > 0) return refusal(409, "run already exists");
    const batch = new Batch(parts, run, most, tasks, hop);
    this.#kept.set(run, batch);
    return batch;
  }

  /** Begins no more tasks. Settles when those that run are over: ending them is for others. */
  async end(reason: string): Promise<void> {
    this.#isEnding = true;
    const batches = [...this.#kept.values()];
    for (const batch of batches) batch.end(reason);
    await Promise.all(batches.map(({ over }) => over));
  }
}

/** Throws the reason of `caller.gone` if the caller leaves while it waits. The batch goes on. */
export async function startBatch(
  parts: BatchParts & WaitParts & { readonly batches: Batches },
  caller: Caller,
  question: BatchQuestion,
): Promise<Answer> {
  const batch = parts.batches.begin(parts, question, caller.hop);
  if (!(batch instanceof Batch)) return batch;
  const { run, most } = batch;
  const { timeout, attention } = question;
  if (timeout !== null) return waitForBatch(parts, caller, batch, { run, timeout, summary: true, ...(attention === true ? { attention: true } : {}) });
  const tasks = batch.rows().map(({ id, target, sid, status }) => ({ id, target, sid, status }));
  return { status: 200, body: { run, max_concurrent: most, counts: countsOf(tasks), tasks } };
}

/** For another paihuo that asks for a batch by its label: whether a task of it is on a third machine. */
export async function isSecondHop({ store, nodes }: BatchParts, caller: Caller, batch: Batch): Promise<boolean> {
  if (!caller.hop) return false;
  const rows = batch.rows();
  const routes = await nodes.routes(rows.map(({ target }) => String(target)));
  return routes.some((route) => route !== null) || rows.some(({ sid }) => typeof sid === "string" && isOnNode(store.get(sid)));
}

/** The wait for a batch that is remembered. Its rows are there with or without a summary. */
export async function waitForBatch(parts: BatchParts & WaitParts, caller: Caller, batch: Batch, question: WaitQuestion): Promise<Answer> {
  const { run, most } = batch;
  const { clock, far } = parts;
  const onAttention = question.attention === true;
  const [wantsNone, began] = ["summary" in question && question.summary === false, clock.now()];
  if (batch.lost.length > 0) {
    // It may go on after our time. Then the conclusions are there for the next one who waits.
    const asked = askAgain(parts, batch, Math.min(question.timeout, far.pace.fetchMs / 1000));
    await unlessEnded([caller.gone, parts.ending], within(clock, question.timeout * 1000, asked));
  }
  const left = Math.max(0, question.timeout - (clock.now() - began) / 1000);
  return untilOver(parts, caller, (wake) => batch.on(wake), left, () => {
    const sessions = batch.rows();
    const isOver = sessions.every((row) => isRowOver(row, onAttention));
    const words = wantsNone ? {} : { counts: countsOf(sessions), summary: summaryOf(sessions) };
    const body = { run, max_concurrent: most, sessions, timed_out: turnsStillRunning(sessions), ...words };
    return { isOver, answer: () => ({ status: 200, body }) };
  });
}

/**
 * Asks once more for the conclusions that did not come. It is a wait and not only a look: somebody
 * may have sent the session a message elsewhere, and a later turn is running. When that is over,
 * nobody here can tell it from the one of the task. It never fails.
 */
async function askAgain(parts: BatchParts & WaitParts, batch: Batch, timeout: number): Promise<void> {
  try {
    const { body } = await wait(parts, NOBODY, { sids: batch.lost, timeout, summary: true });
    for (const row of (body["sessions"] ?? []) as readonly WaitRow[]) batch.learn(row);
  } catch (error) {
    parts.say(traceOf(error)); // It is a mistake of ours.
  }
}
