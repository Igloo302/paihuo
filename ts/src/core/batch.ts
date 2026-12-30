/**
 * One batch: several tasks that begin in the order given, so many of them at a time.
 *
 * Each task has a row, and what happens to one harms no other. The row tells what its session does
 * until the turn of the task is over, and from then on it stays as it is: the next message in that
 * session is none of the batch. No call ends a batch, and it goes on if nobody waits for it.
 */

import { endForAll, spentSeconds, within } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { describeError, errorCode, traceOf } from "../os/errors.ts";
import { Float } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { oneLine } from "../os/text.ts";
import { refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { followTurn } from "./island-turn.ts";
import { sidOf } from "./session.ts";
import { conclusionIn, isTurnOver, statusOf } from "./summary.ts";
import type { WaitRow } from "./summary.ts";
import { startTask, stopSession } from "./tasks.ts";
import type { StartQuestion, TaskParts } from "./tasks.ts";
import { isRowOver, rowNow } from "./wait.ts";

/** Seconds in line for a place, for a task that has no limit of its own. */
const LINE_SEC = 60;
/** So long the next task waits until the one before it has a place or stands in line. */
const JOIN_MS = 1000;

export interface BatchTask {
  /** Its name in the batch. */
  readonly id: string;
  /** Its label is that of the batch. */
  readonly task: Omit<StartQuestion, "run">;
  /** Seconds for its turn, and before that for its time in line. Null if it has no limit of its own. */
  readonly limit: number | null;
}

export interface BatchParts extends TaskParts {
  readonly clock: Clock;
  readonly say: (line: string) => void;
}

export class Batch {
  readonly run: string;
  /** So many tasks may run at the same time. */
  readonly most: number;
  /** Settles when all tasks are over. It never fails. */
  readonly over: Promise<void>;
  readonly #parts: BatchParts;
  /** What there is to say about each task at this moment. */
  readonly #rows: (() => WaitRow)[];
  readonly #wakes = new Set<() => void>();
  /** Why no more tasks begin, and who has to know of it. */
  #ended: string | null = null;
  readonly #ending = endForAll();
  /** The tasks that are over, but whose conclusions did not come, by their sids. */
  readonly #lost = new Map<string, (row: WaitRow) => void>();

  constructor(parts: BatchParts, run: string, most: number, tasks: readonly BatchTask[]) {
    this.run = run;
    this.most = most;
    this.#parts = parts;
    this.#rows = tasks.map((task) => {
      const row = rowOf(task, { activity: "queued", status: "queued" });
      return () => row;
    });
    this.over = this.#work(tasks);
  }

  rows(): WaitRow[] {
    return this.#rows.map((now) => now());
  }

  get isOver(): boolean {
    return this.rows().every(isRowOver);
  }

  /** Calls `wake` whenever a task is over. Returns a function that ends that. */
  on(wake: () => void): () => void {
    this.#wakes.add(wake);
    return () => void this.#wakes.delete(wake);
  }

  /**
   * Begins no more tasks: they have failed for this reason. Those that run are for others to end;
   * in Vibe Island they go on, but nobody follows them any more.
   */
  end(reason: string): void {
    this.#ended ??= reason;
    this.#ending.abort();
  }

  /** The sids of the tasks that are over, but nobody knows how. */
  get lost(): string[] {
    return [...this.#lost.keys()];
  }

  /** For somebody who has waited for one of these sessions once more: how its turn has ended. */
  learn(row: WaitRow): void {
    if (isTurnOver(row["activity"]) && row["error"] === undefined) this.#lost.get(String(row["sid"]))?.(row);
  }

  async #work(tasks: readonly BatchTask[]): Promise<void> {
    const running = new Set<Promise<void>>();
    for (const [n, task] of tasks.entries()) {
      while (running.size >= this.most) await Promise.race(running);
      const { promise: joined, resolve } = Promise.withResolvers<void>();
      const work = this.#do(n, task, resolve).finally(() => running.delete(work));
      running.add(work);
      // The next one comes behind it, even if its files are read faster. But it does not wait for a disk that hangs.
      await within(this.#parts.clock, JOIN_MS, Promise.race([joined, work]));
    }
    await Promise.all(running);
  }

  /** A task from its start to its end. `joined` is called as soon as the next one may come behind it. */
  async #do(n: number, task: BatchTask, joined: () => void): Promise<void> {
    let sid: JsonValue = null;
    try {
      const answer = await this.#start(task, joined);
      joined();
      const { sid: found, ignored } = answer.body;
      if (typeof found !== "string" || found === "") return this.#settle(n, this.#refusedRow(task, answer));
      sid = found;
      if (sidOf(this.#parts.store, found) === null) await this.#followInIsland(n, task, found);
      else await this.#follow(n, task, found, ignored as WaitRow[string]);
    } catch (error) {
      if (errorCode(error) === "") this.#parts.say(traceOf(error)); // It is not a full disk but a mistake of ours.
      this.#settle(n, { ...failedRow(task, `internal error: ${describeError(error)}`), sid });
    }
  }

  async #start({ task, limit }: BatchTask, joined: () => void): Promise<Answer> {
    if (this.#ended !== null) return refusal(503, this.#ended);
    return startTask(this.#parts, { ...task, run: this.run }, { ms: (limit ?? LINE_SEC) * 1000, joined });
  }

  /** For a task that has no session. That is no reason to refuse the batch. */
  #refusedRow(task: BatchTask, answer: Answer): WaitRow {
    const { status, body } = answer;
    if (status === 503 && this.#ended !== null) return failedRow(task, this.#ended);
    if (status !== 429) return failedRow(task, reasonOf(answer), body["stderr"]);
    const row = failedRow(task, `concurrency limit timeout: ${wordsOf(body["error"]) || "concurrency limit"}`);
    return task.limit === null ? row : { ...row, status: "timed_out" };
  }

  /** Until the turn of the task is over, or its time. */
  async #follow(n: number, task: BatchTask, sid: string, ignored: WaitRow[string]): Promise<void> {
    const { store, clock } = this.#parts;
    const { limit } = task;
    const began = clock.now();
    const now = (): WaitRow => rowOf(task, { ...rowNow(store, sid), ignored });
    const { promise: over, resolve } = Promise.withResolvers<void>();
    let held: WaitRow | null = null;
    /** From this moment on the row stays as it is. Not a moment later: the next turn may begin right away. */
    const hold = (): void => {
      unlisten();
      callOff();
      held = now();
      this.#settle(n, held);
    };
    const look = (): void => {
      if (held !== null || !isRowOver(now())) return;
      hold();
      resolve();
    };
    const unlisten = store.on((change) => {
      if (change.sid === sid) look();
    });
    const late = (): void => {
      hold(); // As long as its agent has not ended, it still runs.
      resolve(this.#stop(sid)); // At once, so that it is the turn of this task that ends.
    };
    const callOff = limit === null ? (): void => undefined : clock.after(limit * 1000, late);
    this.#rows[n] = now;
    look();
    await over;
    if (isRowOver(held ?? {})) return;
    const row = failedRow(task, `task timeout after ${limit}s`);
    const exit = store.get(sid)?.get("process_exit_code") ?? null;
    const spent = new Float(spentSeconds(clock.now() - began));
    this.#settle(n, { ...row, sid, status: "timed_out", duration_sec: spent, process_exit_code: exit, ignored });
  }

  /** The same for a task in Vibe Island, which tells only what it is asked for. */
  async #followInIsland(n: number, task: BatchTask, sid: string): Promise<void> {
    const { clock } = this.#parts;
    const { limit } = task;
    const began = clock.now();
    const spent = (): Float => new Float(spentSeconds(clock.now() - began));
    let attention: WaitRow[string];
    const needs = (found: WaitRow[string]): void => void (attention = found);
    this.#rows[n] = () => rowOf(task, { sid, activity: "processing", status: "running", duration_sec: spent(), attention });
    const end = await followTurn(this.#parts, { sid, limit: limit && limit * 1000, ending: this.#ending.signal, needs });
    const failed = (reason: string, more: WaitRow = {}): void => {
      this.#settle(n, { ...failedRow(task, reason, more["stderr"]), sid, duration_sec: spent(), attention, ...more });
    };
    switch (end.how) {
      case "missing":
        return failed("sid not found", { activity: "missing" });
      case "ended":
        return failed(this.#ended ?? "paihuo is stopping");
      case "trouble":
        return failed(end.why, end.stderr === "" ? {} : { stderr: end.stderr });
      case "late":
        await this.#stop(sid);
        return failed(`task timeout after ${limit}s`, { status: "timed_out" });
      case "over": {
        const over = (row: WaitRow): void => this.#settle(n, rowOf(task, { ...row, sid }));
        const { fields, fetched } = end;
        if (fetched.error !== undefined) {
          this.#lost.set(sid, (row) => {
            this.#lost.delete(sid);
            over(row);
          });
        }
        over({ ...fields, attention, ...fetched, status: statusOf(fields.activity, fetched.result, fetched.error ?? "") });
      }
    }
  }

  /** As /stop does it. */
  async #stop(sid: string): Promise<void> {
    try {
      await stopSession(this.#parts, sid);
    } catch (error) {
      this.#parts.say(`batch stop ${sid} failed: ${describeError(error)}`);
    }
  }

  #settle(n: number, row: WaitRow): void {
    this.#rows[n] = () => row;
    for (const wake of this.#wakes) wake();
  }
}

/** The fields of a row in their order. Those that are undefined are not there. */
function rowOf({ id, task: { target } }: BatchTask, { sid = null, activity, status, ...more }: WaitRow): WaitRow {
  const { result = "", duration_sec = null, process_exit_code = null, attention, error, stderr, ignored } = more;
  return { id, sid, target, activity, status, result, duration_sec, process_exit_code, attention, error, stderr, ignored };
}

function failedRow(task: BatchTask, reason: string, stderr?: Answer["body"][string]): WaitRow {
  const error = oneLine(reason) || "failed";
  const more = stderr ? String(stderr) : undefined;
  return rowOf(task, { activity: "failed", status: "failed", result: conclusionIn(`FAIL ${error}`), error, stderr: more });
}

/** Why a task has no session. Vibe Island may have failed, and that is a 200 as well. */
function reasonOf({ status, body: { error, stderr, stdout } }: Answer): string {
  const words = status === 200 ? [stderr, stdout, error, "start failed"] : [error, stderr, `start failed (HTTP ${status})`];
  return words.map(wordsOf).find((word) => word !== "") ?? "";
}

function wordsOf(value: Answer["body"][string]): string {
  return value ? oneLine(String(value)) : "";
}
