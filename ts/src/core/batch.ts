/**
 * A batch of one task, which is what `paihuo run` sends for a single target.
 *
 * With one task there is nothing to schedule. It is started like any other, and only its answers
 * have the form of a batch, also later. Those with more tasks come with a step of their own, and
 * with them the line in which a task waits for a free place: until then it is refused, like a
 * single one.
 */

import { oneLine } from "../os/text.ts";
import { refusal } from "./answer.ts";
import type { Answer, Caller } from "./answer.ts";
import type { Store } from "./store.ts";
import { conclusionIn, countsOf, summaryOf } from "./summary.ts";
import type { WaitRow } from "./summary.ts";
import { startTask } from "./tasks.ts";
import type { StartQuestion, TaskParts } from "./tasks.ts";
import { isRowOver, rowNow, untilOver } from "./wait.ts";
import type { WaitParts, WaitQuestion } from "./wait.ts";

export interface BatchQuestion {
  /** Its name in the batch. */
  readonly id: string;
  /** `run` is the label of the batch. Without one it gets a new one. */
  readonly task: StartQuestion;
  /** Seconds to wait for the end of the turn; null for an answer at once. */
  readonly timeout: number | null;
  /** So many tasks may run at the same time. With one it is only repeated. */
  readonly most: number;
}

/** So many are remembered, in memory only. After that, or after a restart, a label stands for the sessions. */
const KEPT_MAX = 64;
const TAKEN = 409;
/** With these the whole call is refused. With any other only its task has failed. */
const REFUSED: readonly number[] = [TAKEN, 429, 501, 503];

interface Batch {
  readonly run: string;
  readonly most: number;
  /** The sessions that were started. */
  readonly sids: readonly string[];
  readonly rows: () => readonly WaitRow[];
}

export interface BatchParts extends TaskParts {
  readonly batches: Batches;
}

export class Batches {
  /** By their labels, the oldest first. */
  readonly #kept = new Map<string, Batch>();

  get(run: string): Batch | undefined {
    return this.#kept.get(run);
  }

  /** Makes room among those that are over. */
  keep(batch: Batch): void {
    const over = [...this.#kept.values()].filter(({ rows }) => rows().every(isRowOver));
    for (const { run } of over.slice(0, Math.max(0, this.#kept.size + 1 - KEPT_MAX))) this.#kept.delete(run);
    this.#kept.set(batch.run, batch);
  }
}

/** `wait` is that of the Core. */
export async function startBatch(
  parts: BatchParts,
  caller: Caller,
  { id, task, timeout, most }: BatchQuestion,
  wait: (caller: Caller, question: WaitQuestion) => Promise<Answer>,
): Promise<Answer> {
  const { store, batches, queue } = parts;
  const run = task.run ?? `run-${crypto.randomUUID().replaceAll("-", "").slice(0, 12)}`;
  // One after the other: of two with the same label, the second one has to see the first.
  const { status, body } = await queue.run(`run ${run}`, async () => {
    if (batches.get(run) !== undefined || store.run(run).length > 0) return refusal(TAKEN, "run already exists");
    const answer = await startTask(parts, { ...task, run });
    if (!REFUSED.includes(answer.status)) batches.keep({ run, most, ...rowsOf(store, id, task.target, answer.body) });
    return answer;
  });
  if (REFUSED.includes(status)) return { status, body };
  if (timeout !== null) return wait(caller, { run, timeout, summary: true });
  const rows = batches.get(run)?.rows() ?? [];
  const tasks = rows.map(({ id, target, sid, status, error }) => ({ id, target, sid, status, error }));
  return { status: 200, body: { run, max_concurrent: most, counts: countsOf(rows), tasks } };
}

/** The wait for a batch that is remembered. Its rows are there with or without a summary. */
export function waitForBatch(
  parts: WaitParts,
  caller: Caller,
  { run, most, sids, rows }: Batch,
  question: WaitQuestion,
): Promise<Answer> {
  const wantsNone = "summary" in question && question.summary === false;
  return untilOver(parts, caller, sids, question.timeout, () => {
    const sessions = rows();
    const isOver = sessions.every(isRowOver);
    const words = wantsNone ? {} : { counts: countsOf(sessions), summary: summaryOf(sessions) };
    const body = { run, max_concurrent: most, sessions, timed_out: !isOver, ...words };
    return { isOver, answer: () => ({ status: 200, body }) };
  });
}

/** What there is to say about the only task, from what came of its start. */
function rowsOf(store: Store, id: string, target: string, body: Answer["body"]): Pick<Batch, "sids" | "rows"> {
  const { sid, ignored } = body;
  if (typeof sid !== "string") {
    const row = failedRow(id, target, body);
    return { sids: [], rows: () => [row] };
  }
  const look = (): WaitRow => {
    const { sid: _sid, activity, status, result, duration_sec, process_exit_code, target: _target, ...more } = rowNow(store, sid);
    return { id, sid, target, activity, status, result, duration_sec, process_exit_code, ...more, ignored: ignored as WaitRow[string] };
  };
  // With the end of its turn the row is settled: the next message in the session is none of the batch.
  let last: WaitRow | null = null;
  const unlisten = store.on((change) => {
    if (change.sid !== sid || !isRowOver(look())) return;
    last = look();
    unlisten();
  });
  return { sids: [sid], rows: () => [last ?? look()] };
}

/** For a task that could not even start: that is no reason to refuse the batch. */
function failedRow(id: string, target: string, { error, stderr }: Answer["body"]): WaitRow {
  const [reason, more] = [oneLine(String(error || stderr || "")) || "start failed", String(stderr ?? "")];
  const state = { activity: "failed", status: "failed", result: conclusionIn(`FAIL ${reason}`) };
  const numbers = { duration_sec: null, process_exit_code: null };
  return { id, sid: null, target, ...state, ...numbers, error: reason, stderr: more || undefined };
}
