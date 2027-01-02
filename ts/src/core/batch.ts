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
import { Float, isTruthy } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { textOf } from "../os/loose.ts";
import { firstCharacters, oneLine } from "../os/text.ts";
import { WORDS_MAX, refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { concluded } from "./elsewhere.ts";
import type { ControlPlane } from "./control-plane.ts";
import type { FarTurn } from "./elsewhere.ts";
import { frozen } from "./frozen.ts";
import { followInIsland } from "./island-turn.ts";
import { isRoute } from "./node-sessions.ts";
import { followOnNode } from "./node-turn.ts";
import { sidOf } from "./session.ts";
import { conclusionIn, isRowOver, isTurnOver } from "./summary.ts";
import { ACTIVITY, messageOfEntry, timeoutResult } from "./waiting-approval.ts";
import type { WaitRow } from "./summary.ts";
import { startTask, stopSession } from "./tasks.ts";
import type { StartQuestion, TaskParts } from "./tasks.ts";
import { rowNow } from "./wait-rows.ts";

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
  readonly control: ControlPlane;
  readonly ending: AbortSignal;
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
  /** Why no more tasks begin, and who has to know of it. */
  #ended: string | null = null;
  readonly #ending = endForAll();
  /** The tasks that are over, but whose conclusions did not come, by their sids. */
  readonly #lost = new Map<string, { readonly isLater: () => boolean; readonly settle: (row: WaitRow) => void }>();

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
    return this.rows().every((row) => isRowOver(row));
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

  /**
   * The sids of the tasks that are over, but nobody knows how. After the next message in such a
   * session nobody ever will: whoever has it only knows how its last turn went.
   */
  get lost(): string[] {
    return [...this.#lost].filter(([, { isLater }]) => !isLater()).map(([sid]) => sid);
  }

  /** For somebody who has waited for one of these sessions once more: how its turn has ended. */
  learn(row: WaitRow): void {
    const sid = String(row["sid"]);
    if (!isTurnOver(row["activity"]) || row["error"] || !this.lost.includes(sid)) return;
    this.#lost.get(sid)?.settle(row);
    this.#lost.delete(sid);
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
      await (sidOf(this.#parts.store, found) === null ? this.#followElsewhere(n, task, found, unused) : this.#follow(n, task, found, unused));
    } catch (error) {
      if (errorCode(error) === "") this.#parts.say(traceOf(error)); // It is not a full disk but a mistake of ours.
      this.#settle(n, { ...failedRow(task, `internal error: ${describeError(error)}`), sid });
    }
  }

  async #start({ task, limit }: BatchTask, joined: () => void): Promise<Answer> {
    while (this.#parts.control.paused && this.#ended === null && !this.#parts.ending.aborted) {
      const stop = AbortSignal.any([this.#ending.signal, this.#parts.ending]);
      await this.#parts.control.waitWhilePaused(stop);
    }
    if (this.#ended !== null) return refusal(503, this.#ended);
    return startTask(
      this.#parts,
      { ...task, run: this.run },
      { ms: (limit ?? LINE_SEC) * 1000, joined, pause: this.#parts.control },
      this.#hop,
    );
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
      resolve(this.#stopped(sid, stopSession(this.#parts, sid))); // At once, so that it is the turn of this task that ends.
    };
    const callOff = limit === null ? (): void => undefined : clock.after(limit * 1000, late);
    this.#rows[n] = now;
    look();
    await over;
    if (isRowOver(held ?? {})) return;
    const entry = store.get(sid);
    const reason = entry?.get("activity") === ACTIVITY ? timeoutResult(messageOfEntry(entry)) : `task timeout after ${limit}s`;
    const row = failedRow(task, reason);
    const exit = store.get(sid)?.get("process_exit_code") ?? null;
    const spent = new Float(spentSeconds(clock.now() - began));
    this.#settle(n, { ...row, sid, status: "timed_out", duration_sec: spent, process_exit_code: exit, ignored });
  }

  /** The same for a session on another machine or in Vibe Island, which has to be asked again and again. */
  async #followElsewhere(n: number, task: BatchTask, sid: string, ignored: WaitRow[string]): Promise<void> {
    const { far, clock } = this.#parts;
    const [{ limit }, began, ending] = [task, clock.now(), this.#ending.signal];
    let attention: WaitRow[string];
    const spent = (): Float => new Float(spentSeconds(clock.now() - began));
    const now = (row: WaitRow): WaitRow => rowOf(task, { sid, duration_sec: spent(), attention, ignored, ...row });
    const settle = (row: WaitRow): void => this.#settle(n, now(row));
    this.#rows[n] = () => now({ activity: "processing", status: "running" });
    const place = await far.placeOf(sid, false);
    if (place !== null && !isRoute(place)) return settle(failure(place.body["error"]));
    const turn: FarTurn = { began, limit, ending, needs: (found) => void (attention = isTruthy(found) ? found : undefined) };
    const end = await (place === null ? followInIsland(this.#parts, sid, turn) : followOnNode(far, clock, place, turn));
    switch (end.how) {
      case "ended": // Its session goes on, and nobody here ends it.
        return settle(failure(this.#ended ?? ""));
      case "failed":
        return settle({ ...failure(end.why, end.stderr), activity: end.activity ?? "failed" });
      case "late":
        await this.#stopped(sid, place === null ? stopSession(this.#parts, sid) : far.stop(place, ending)); // Until then it still runs.
        return settle({ ...failure(`task timeout after ${limit}s`), status: "timed_out" });
      case "over": {
        const { said, fetched } = end;
        const numbers = { duration_sec: said.get("duration_sec") ?? null, process_exit_code: said.get("process_exit_code") ?? null };
        if (fetched.isLater !== undefined) this.#lost.set(sid, { isLater: fetched.isLater, settle });
        settle(concluded({ activity: said.get("activity") ?? null, ...numbers }, fetched));
      }
    }
  }

  /** Looks at the answer to a /stop. The row says only that the time was up, so if the session goes on all the same, the log has to say it. */
  async #stopped(sid: string, answer: Promise<Answer>): Promise<void> {
    const failed = (why: string): void => this.#parts.say(`batch stop ${sid} failed: ${why}`);
    try {
      const { status, body } = await answer;
      if (status === 200 && !isTruthy(body["exit_code"] as JsonValue | undefined)) return;
      failed(firstCharacters(oneLine(wordsOf(body["error"]) || wordsOf(body["stderr"])), WORDS_MAX) || `HTTP ${status}`);
    } catch (error) {
      failed(describeError(error));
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
  const { result = "", duration_sec = null, process_exit_code = null, attention, waiting, error, stderr, ignored } = more;
  return { id, sid, target, activity, status, result, duration_sec, process_exit_code, attention, waiting, error, stderr, ignored };
}

function failedRow(task: BatchTask, reason: string, stderr?: Answer["body"][string]): WaitRow {
  return rowOf(task, failure(reason, stderr));
}

function failure(reason: Answer["body"][string], stderr?: Answer["body"][string]): WaitRow {
  const error = oneLine(wordsOf(reason)) || "failed";
  const more = firstCharacters(wordsOf(stderr), WORDS_MAX) || undefined;
  return { activity: "failed", status: "failed", result: conclusionIn(`FAIL ${error}`), error, stderr: more };
}

/** Why a task has no session. Vibe Island may have failed, and that is a 200 as well. */
function reasonOf({ status, body: { error, stderr, stdout } }: Answer): string {
  const words = status === 200 ? [stderr, stdout, error, "start failed"] : [error, stderr, `start failed (HTTP ${status})`];
  return words.map(wordsOf).find((word) => word !== "") ?? "";
}

/** What a node calls an error may be anything. */
function wordsOf(value: Answer["body"][string]): string {
  return textOf(value as JsonValue | undefined);
}
