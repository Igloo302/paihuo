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
import { firstCharacters, oneLine } from "../os/text.ts";
import { WORDS_MAX, refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { frozen } from "./frozen.ts";
import { wordsIn } from "./node-answers.ts";
import { isRoute } from "./node-sessions.ts";
import { FarFollower } from "./node-tasks.ts";
import { OVER } from "./node-waits.ts";
import { conclusionIn } from "./summary.ts";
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
  /** Whether another paihuo has sent it. Then no task of it goes on to a third one. */
  readonly #hop: boolean;
  /** Aborted when no more tasks begin. Nobody here ends those on other machines, so nobody waits for them any more. */
  readonly #ending = endForAll();
  /** The sessions on other machines whose conclusion did not come, and what becomes of their rows if it does. */
  readonly #unclear = new Map<string, { readonly isLater: () => boolean; readonly clear: (row: WaitRow) => void }>();
  /** Why no more tasks begin. */
  #ended: string | null = null;

  constructor(parts: BatchParts, run: string, most: number, tasks: readonly BatchTask[], hop = false) {
    this.run = run;
    this.most = most;
    this.#parts = parts;
    this.#hop = hop;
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

  /** Begins no more tasks: they have failed for this reason. Those that run are for others to end. */
  end(reason: string): void {
    this.#ended ??= reason;
    this.#ending.abort();
  }

  /** The sessions whose turn is over, but nobody has said how it went. After the next message nobody can any more. */
  get unclear(): string[] {
    return [...this.#unclear].filter(([, { isLater }]) => !isLater()).map(([sid]) => sid);
  }

  /** What somebody has found out about them since, in the rows of a wait. */
  clear(rows: readonly WaitRow[]): void {
    const left = this.unclear;
    for (const row of rows) {
      const sid = String(row["sid"]);
      if (left.includes(sid) && OVER.includes(row["activity"]) && !row["error"]) this.#unclear.get(sid)?.clear(row);
    }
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
      const { status, body: { sid: found, ignored } } = answer;
      // A refusal may name a session, too. That one does not belong to this task.
      if (status !== 200 || typeof found !== "string" || found === "") return this.#settle(n, this.#refusedRow(task, answer));
      sid = found;
      const unused = ignored as WaitRow[string];
      await (found.includes("/") ? this.#followFar(n, task, found, unused) : this.#follow(n, task, found, unused));
    } catch (error) {
      if (errorCode(error) === "") this.#parts.say(traceOf(error)); // It is not a full disk but a mistake of ours.
      this.#settle(n, { ...failedRow(task, `internal error: ${describeError(error)}`), sid });
    }
  }

  async #start({ task, limit }: BatchTask, joined: () => void): Promise<Answer> {
    if (this.#ended !== null) return refusal(503, this.#ended);
    return startTask(this.#parts, { ...task, run: this.run }, { ms: (limit ?? LINE_SEC) * 1000, joined }, this.#hop);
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

  /** The same for a session on another machine: that one is asked, again and again. */
  async #followFar(n: number, task: BatchTask, sid: string, ignored: WaitRow[string]): Promise<void> {
    const { far, clock } = this.#parts;
    const began = clock.now();
    const spent = (): Float => new Float(spentSeconds(clock.now() - began));
    const failed = (reason: string): void => this.#settle(n, { ...failedRow(task, reason), sid, duration_sec: spent(), ignored });
    let follower: FarFollower | null = null;
    this.#rows[n] = () => rowOf(task, { sid, activity: "processing", status: "running", duration_sec: spent(), attention: follower?.attention, ignored });
    const place = await far.placeOf(sid, false);
    if (!isRoute(place)) return failed("node is gone");
    follower = new FarFollower(far, clock, { route: place, began, limit: task.limit });
    const end = await follower.end(this.#ending.signal);
    if (end === null) return failed(this.#ended ?? "");
    if (end.isUnclear) {
      const clear = (row: WaitRow): void => {
        this.#unclear.delete(sid);
        this.#settle(n, rowOf(task, { ...row, ignored }));
      };
      this.#unclear.set(sid, { isLater: follower.isLater, clear });
    }
    this.#settle(n, rowOf(task, { ...end, sid, ignored }));
  }

  /** As /stop does it. */
  async #stop(sid: string): Promise<void> {
    try {
      await stopSession(this.#parts, sid);
    } catch (error) {
      this.#parts.say(`batch stop ${sid} failed: ${describeError(error)}`);
    }
  }

  /** The row gets copies of its texts: one that was cut out of a long answer of a node would keep all of that in memory. */
  #settle(n: number, row: WaitRow): void {
    const fields = Object.entries(row).map(([name, value]) => [name, value === undefined ? value : frozen(value)]);
    const kept = Object.fromEntries(fields) as WaitRow;
    this.#rows[n] = () => kept;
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
  const more = firstCharacters(wordsOf(stderr), WORDS_MAX) || undefined;
  return rowOf(task, { activity: "failed", status: "failed", result: conclusionIn(`FAIL ${error}`), error, stderr: more });
}

/** Why a task has no session. Vibe Island may have failed, and that is a 200 as well. */
function reasonOf({ status, body: { error, stderr, stdout } }: Answer): string {
  const words = status === 200 ? [stderr, stdout, error, "start failed"] : [error, stderr, `start failed (HTTP ${status})`];
  return words.map(wordsOf).find((word) => word !== "") ?? "";
}

/** What a node calls an error may be anything. */
function wordsOf(value: Answer["body"][string]): string {
  return wordsIn(value as JsonValue | undefined);
}
