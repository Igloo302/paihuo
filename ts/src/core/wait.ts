/**
 * Waits for the end of turns.
 *
 * Nobody looks again and again: the Store tells of every change, so a wait costs a listener and a
 * timer. Only Vibe Island has to be asked. What a wait says is over is on the disk, or the disk does
 * not take it: otherwise a crash could make a turn that has failed of one that was told to be done.
 */

import { unlessEnded } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { isTruthy } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { refusal } from "./answer.ts";
import type { Answer, Caller } from "./answer.ts";
import type { Entry } from "./frozen.ts";
import type { Island } from "./island.ts";
import { IslandRows } from "./island-rows.ts";
import { IslandWatch, askedByOne } from "./island-watch.ts";
import { agentOf, detailsOf, entryNow, isOnNode, nodeProblem, sidOf, sidProblem, stateOf } from "./session.ts";
import type { Store } from "./store.ts";
import { MISSING, conclusionIn, countsOf, isTurnOver, statusOf, summaryOf } from "./summary.ts";
import type { WaitRow } from "./summary.ts";

/** Seconds. Whoever wants to wait for longer asks again. */
export const WAIT_MAX_SEC = 600;
/** Of one wait. */
export const SIDS_MAX = 32;
const NOT_FOUND = "sid not found";

/** `timeout` is in seconds. No name has spaces around it. */
export type WaitQuestion =
  | { readonly sid: string; readonly timeout: number }
  /** With `summary`, each row has the conclusion too. */
  | { readonly sids: readonly string[]; readonly timeout: number; readonly summary: boolean }
  /** Null for what is usual: a summary for a batch, and none for other runs. */
  | { readonly run: string; readonly timeout: number; readonly summary: boolean | null };

export interface WaitParts {
  readonly store: Store;
  readonly clock: Clock;
  readonly island: Island;
  /** Aborted when paihuo ends. What has ended until then is still told. */
  readonly ending: AbortSignal;
}

/** What there is to say at one moment. */
interface Look {
  readonly isOver: boolean;
  readonly answer: () => Answer;
}

/** Throws the reason of `caller.gone` as soon as that is aborted. */
export async function wait(parts: WaitParts, caller: Caller, question: WaitQuestion): Promise<Answer> {
  if ("sid" in question) return waitForOne(parts, caller, question.sid, question.timeout);
  const { timeout, summary } = question;
  if ("sids" in question) return waitForSeveral(parts, caller, question.sids, timeout, summary === true);
  const { run } = question;
  const sids = parts.store.run(run);
  if (sids.length === 0) return refusal(404, "run not found");
  if (summary !== true) return waitForRun(parts, caller, run, sids, timeout);
  const { status, body } = await waitForSeveral(parts, caller, sids, timeout, true);
  return status === 200 ? { status, body: { ...body, run } } : { status, body };
}

async function waitForOne(parts: WaitParts, caller: Caller, asked: string, timeout: number): Promise<Answer> {
  const { store } = parts;
  const problem = nodeProblem(store, asked) ?? sidProblem(store, asked);
  if (problem !== null) return problem;
  const sid = sidOf(store, asked);
  if (sid === null) return waitForIsland(parts, caller, asked, timeout);
  return untilOver(parts, caller, changesOf(store, [sid]), timeout, () => {
    const entry = entryNow(store, sid);
    if (entry === undefined) return { isOver: true, answer: () => refusal(404, NOT_FOUND) };
    return lookAt(sid, stateOf(entry).activity, entry);
  });
}

function waitForIsland(parts: WaitParts, caller: Caller, asked: string, timeout: number): Promise<Answer> {
  const watch = new IslandWatch(parts, [asked]);
  return untilOver(parts, caller, () => () => undefined, timeout, () => {
    const row = watch.rowOf(asked);
    if (row === null) return { isOver: true, answer: () => refusal(404, NOT_FOUND) };
    return lookAt(row.get("sid") ?? asked, row.get("activity") ?? null, row);
  }, askedByOne(watch));
}

function lookAt(sid: JsonValue, activity: JsonValue, row: Entry): Look {
  const isOver = isTurnOver(activity);
  const body = { sid, activity, timed_out: !isOver, ...detailsOf(row) };
  return { isOver, answer: () => ({ status: 200, body }) };
}

/** For a run that is no batch, without conclusions: the rows say only what the sessions do. */
async function waitForRun(
  parts: WaitParts,
  caller: Caller,
  run: string,
  sids: readonly string[],
  timeout: number,
): Promise<Answer> {
  const { store } = parts;
  const places = sids.map((asked) => ({ asked, isFar: isOnNode(store.get(asked)), sid: sidOf(store, asked) }));
  if (caller.hop && places.some(({ isFar }) => isFar)) return refusal(400, "no second hop");
  const others = places.flatMap(({ asked, isFar, sid }) => (isFar || sid !== null ? [] : [asked]));
  const watch = new IslandWatch(parts, others);
  const rowNow = ({ asked, isFar, sid }: (typeof places)[number]): WaitRow => {
    // It may still run there, so this row is never over.
    if (isFar) return { sid: asked, activity: null, ...detailsOf(undefined), error: "node is gone" };
    if (sid === null) return { sid: asked, activity: watch.activityOf(asked), ...detailsOf(watch.rowOf(asked) ?? undefined) };
    const entry = entryNow(store, sid);
    return { sid: asked, activity: entry === undefined ? MISSING : stateOf(entry).activity, ...detailsOf(entry) };
  };
  const ours = places.flatMap(({ sid }) => sid ?? []);
  return untilOver(parts, caller, changesOf(store, ours), timeout, () => {
    const sessions = places.map(rowNow);
    const isOver = sessions.every(isRowOver);
    return { isOver, answer: () => ({ status: 200, body: { run, sessions, timed_out: !isOver } }) };
  }, others.length === 0 ? null : askedByOne(watch));
}

/** Trouble with one session does not hide the others: its row tells of it. */
async function waitForSeveral(
  parts: WaitParts,
  caller: Caller,
  asked: readonly string[],
  timeout: number,
  summary: boolean,
): Promise<Answer> {
  if (asked.length > SIDS_MAX) return refusal(400, `at most ${SIDS_MAX} sids allowed`);
  const island = new IslandRows(parts);
  const places = [...new Set(asked)].map((sid) => placeOf(parts, island, sid));
  const ours = places.flatMap(({ sid }) => sid ?? []);
  let [rows, isOver]: [readonly WaitRow[], boolean] = [[], false];
  const { status, body } = await untilOver(parts, caller, changesOf(parts.store, ours), timeout, () => {
    rows = places.map(({ rowNow }) => rowNow());
    isOver = rows.every(isRowOver);
    return { isOver, answer: () => ({ status: 200, body: {} }) };
  }, island);
  if (status !== 200) return { status, body };
  if (!summary) return { status, body: { sessions: rows.map(withoutConclusion), timed_out: !isOver } };
  const sessions = await unlessEnded([caller.gone], island.withConclusions(rows, [caller.gone, parts.ending])) ?? rows;
  caller.gone.throwIfAborted();
  return { status, body: { sessions, timed_out: !isOver, counts: countsOf(sessions), summary: summaryOf(sessions) } };
}

export function isRowOver({ activity }: WaitRow): boolean {
  return isTurnOver(activity) || activity === MISSING;
}

function withoutConclusion({ result: _result, status: _status, ...row }: WaitRow): WaitRow {
  return row;
}

interface Place {
  /** The full sid. Null if it is none of ours: then its row never changes. */
  readonly sid: string | null;
  readonly rowNow: () => WaitRow;
}

function placeOf({ store }: WaitParts, island: IslandRows, asked: string): Place {
  const sid = sidOf(store, asked);
  const known = store.get(asked) ?? (sid === null ? undefined : store.get(sid));
  const target = isTruthy(known?.get("target")) ? known?.get("target") : undefined;
  const problem = nodeProblem(store, asked) ?? sidProblem(store, asked);
  if (problem === null && sid !== null) return { sid, rowNow: () => rowNow(store, sid, asked, target) };
  if (problem === null) return { sid: null, rowNow: island.add(asked, target) };
  const row = rowOfTrouble(asked, target, problem);
  return { sid: null, rowNow: () => row };
}

function rowOfTrouble(sid: string, target: JsonValue | undefined, { status, body }: Answer): WaitRow {
  const [error, stderr] = [String(body["error"]), body["stderr"]];
  const activity = status === 404 ? MISSING : "failed";
  const more = { target, error, stderr: typeof stderr === "string" ? stderr : undefined };
  return { sid, activity, ...detailsOf(undefined), ...more, result: conclusionIn(`FAIL ${error}`), status: "failed" };
}

/** The row of a session of ours, with its conclusion. If it is gone, `asked` and `target` are all that is known of it. */
export function rowNow(store: Store, sid: string, asked = sid, target?: JsonValue): WaitRow {
  const entry = entryNow(store, sid);
  return entry === undefined ? rowOfTrouble(asked, target, refusal(404, NOT_FOUND)) : rowWithConclusion(sid, entry);
}

function rowWithConclusion(sid: string, entry: Entry): WaitRow {
  const { attention, ...numbers } = detailsOf(entry);
  const { activity, result } = stateOf(entry);
  const line = conclusionIn(result);
  return { sid, activity, ...numbers, target: agentOf(entry), attention, result: line, status: statusOf(activity, line, "") };
}

/** Somebody who has to be asked what the sessions do, because the Store does not know it. */
export interface Asked {
  /** When to ask him again, by the clock, if the wait is over at `end`. */
  next(end: number): number;
  /** An answer ends the wait: something is wrong, and nobody knows more. */
  ask(): Promise<Answer | null>;
}

/** Calls `wake` whenever something has happened that may end a wait. Returns a function that ends that. */
export type Listen = (wake: () => void) => () => void;

export function changesOf(store: Store, sids: readonly string[]): Listen {
  const all = new Set(sids);
  return (wake) => store.on(({ sid }) => {
    if (all.has(sid)) wake();
  });
}

/**
 * Looks now, and again whenever there is news, until all is over or the time is up. Each look and
 * its answer are of one moment.
 */
export async function untilOver(
  parts: Pick<WaitParts, "store" | "clock" | "ending">,
  { gone }: Caller,
  listen: Listen,
  timeout: number,
  look: () => Look,
  asked: Asked | null = null,
): Promise<Answer> {
  const { store, clock, ending } = parts;
  const end = clock.now() + timeout * 1000;
  for (;;) {
    if (asked !== null && clock.now() >= asked.next(end)) {
      const trouble = await unlessEnded([gone, ending], asked.ask());
      if (trouble) return trouble;
      gone.throwIfAborted();
      if (trouble === undefined) return refusal(503, "paihuo is stopping"); // Before it has told anything.
    }
    let seen = look();
    if (seen.isOver) {
      await store.saved().catch(() => undefined); // The writer has told why.
      seen = look(); // The next turn may have begun meanwhile.
    }
    gone.throwIfAborted(); // Not earlier: from here on to news() nothing can come in between.
    if (seen.isOver || clock.now() >= end) return seen.answer();
    if (ending.aborted) return refusal(503, "paihuo is stopping");
    await news(clock, listen, [gone, ending], Math.min(end, asked?.next(end) ?? end) - clock.now());
  }
}

/**
 * An answer that tells what sessions do, when all of that is on the disk or the disk has refused
 * it. As in untilOver(): a crash could make a failure of a turn that somebody was told to be done.
 */
export async function onceSaved<T>(store: Store, answer: T | Promise<T>): Promise<T> {
  const found = await answer;
  await store.saved().catch(() => undefined); // The writer has told why.
  return found;
}

/** Until there is something new, the time is up, or there is no reason to wait any more. */
async function news(clock: Clock, listen: Listen, ends: readonly AbortSignal[], ms: number): Promise<void> {
  const { promise, resolve } = Promise.withResolvers<void>();
  const wake = (): void => resolve();
  const unlisten = listen(wake);
  const callOff = clock.after(ms, wake);
  for (const signal of ends) signal.addEventListener("abort", wake);
  try {
    await promise;
  } finally {
    unlisten();
    callOff();
    for (const signal of ends) signal.removeEventListener("abort", wake);
  }
}
