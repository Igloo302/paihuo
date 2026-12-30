/**
 * Waits for the end of turns.
 *
 * Nobody looks again and again: the Store tells of every change, so a wait costs a listener and a
 * timer. What it says is over is on the disk, or the disk does not take it: otherwise a crash could
 * make a turn that has failed of one that was told to be done. Only sessions on nodes are asked
 * about, see node-waits.ts.
 */

import type { Clock } from "../os/clock.ts";
import { isTruthy } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { refusal } from "./answer.ts";
import type { Answer, Caller } from "./answer.ts";
import { concluded, farRow } from "./far-rows.ts";
import type { Entry } from "./frozen.ts";
import type { Island } from "./island.ts";
import { isRoute } from "./node-sessions.ts";
import type { NodeSessions, Place } from "./node-sessions.ts";
import { MISSING, NOT_FOUND, OVER } from "./node-waits.ts";
import type { NodeWatch } from "./node-waits.ts";
import { SECOND_HOP } from "./nodes.ts";
import { agentOf, detailsOf, entryNow, isOnNode, sidOf, sidProblem, stateOf } from "./session.ts";
import type { Store } from "./store.ts";
import { conclusionIn, countsOf, statusOf, summaryOf } from "./summary.ts";
import type { WaitRow } from "./summary.ts";

/** Seconds. Whoever wants to wait for longer asks again. */
export const WAIT_MAX_SEC = 600;
/** Of one wait. */
export const SIDS_MAX = 32;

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
  readonly far: NodeSessions;
  /** Aborted when paihuo ends. What has ended until then is still told. */
  readonly ending: AbortSignal;
}

/** What there is to say at one moment. */
interface Look<T> {
  readonly isOver: boolean;
  readonly answer: () => T;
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
  const { store, island, far } = parts;
  const problem = (await far.wait(caller, asked, timeout)) ?? sidProblem(store, asked);
  if (problem !== null) return problem;
  const sid = sidOf(store, asked);
  if (sid === null) return island.sessions();
  return untilOver(parts, caller, changesOf(store, [sid]), timeout, () => {
    const entry = entryNow(store, sid);
    if (entry === undefined) return { isOver: true, answer: () => refusal(404, NOT_FOUND) };
    const { activity } = stateOf(entry);
    const isOver = OVER.includes(activity);
    const body = { sid, activity, timed_out: !isOver, ...detailsOf(entry) };
    return { isOver, answer: () => ({ status: 200, body }) };
  });
}

/** For a run that is no batch, without conclusions: the rows say only what the sessions do. */
async function waitForRun(
  parts: WaitParts,
  caller: Caller,
  run: string,
  sids: readonly string[],
  timeout: number,
): Promise<Answer> {
  const { store, island } = parts;
  // One on a node may look like one of ours.
  const places = sids.map((asked) => ({ asked, sid: isOnNode(store.get(asked)) ? null : sidOf(store, asked) }));
  const away = places.filter(({ sid }) => sid === null).map(({ asked }) => asked);
  const [isFar, end] = [away.filter((sid) => isOnNode(store.get(sid))), parts.clock.now() + timeout * 1000];
  if (caller.hop && isFar.length > 0) return SECOND_HOP;
  if (isFar.length < away.length) return island.sessions();
  const found = await parts.far.placesOf(away, false).then((routes) => new Map(away.map((sid, n) => [sid, routes[n] ?? null])));
  const seen = await untilAllOver(parts, caller, places.flatMap(({ sid }) => sid ?? []), found, end, (watch) =>
    places.map(({ asked, sid }): WaitRow => {
      if (sid === null) return watch.row(asked);
      const entry = entryNow(store, sid);
      return { sid: asked, activity: entry === undefined ? MISSING : stateOf(entry).activity, ...detailsOf(entry) };
    }));
  return "status" in seen ? seen : { status: 200, body: { run, sessions: seen.rows, timed_out: !seen.isOver } };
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
  const [sids, end] = [[...new Set(asked)], parts.clock.now() + timeout * 1000];
  const known = sids.map((sid) => knownOf(parts, sid)); // As it is now: a session may go while nodes.json is read.
  const places = await parts.far.placesOf(sids, caller.hop);
  if (places.includes(SECOND_HOP)) return SECOND_HOP;
  const rows = known.map((one, n) => placeOf(parts, one, places[n] ?? null));
  const away = new Map(places.flatMap((place, n) => (isRoute(place) ? [[sids[n] ?? "", place]] : [])));
  const found = await untilAllOver(parts, caller, rows.flatMap(({ sid }) => sid ?? []), away, end, (watch) => rows.map(({ rowNow }) => rowNow(watch)));
  if ("status" in found) return found;
  const timed_out = !found.isOver;
  if (!summary) return { status: 200, body: { sessions: found.rows.map(withoutConclusion), timed_out } };
  const sessions = await concluded(parts.far, caller, found.rows, away);
  return { status: 200, body: { sessions, timed_out, counts: countsOf(sessions), summary: summaryOf(sessions) } };
}

/** All rows of one moment. */
interface Rows {
  readonly rows: readonly WaitRow[];
  readonly isOver: boolean;
}

/** Until all rows are over or the time is up; `end` is by the clock. Those `away` are on nodes, or on none that is still there. An answer if paihuo ends before. */
async function untilAllOver(
  parts: WaitParts,
  caller: Caller,
  ours: readonly string[],
  away: ReadonlyMap<string, Place>,
  end: number,
  rowsNow: (watch: NodeWatch) => readonly WaitRow[],
): Promise<Rows | Answer> {
  const changes = changesOf(parts.store, ours);
  const timeout = Math.max(0, end - parts.clock.now()) / 1000;
  const watch = parts.far.watch(away, timeout);
  const listen: Listen = (wake) => {
    const offs = [changes(wake), watch.on(wake)];
    return () => offs.forEach((off) => off());
  };
  const look = (isLate: boolean) => (): Look<Rows> => {
    const rows = rowsNow(watch);
    const isOver = rows.every(isRowOver);
    return { isOver: isOver || (isLate && !watch.isOpen), answer: () => ({ rows, isOver }) };
  };
  try {
    const found = await untilOver(parts, caller, listen, timeout, look(false));
    if ("status" in found || found.isOver || !watch.isOpen) return found;
    // The last answers of the nodes may be on their way. The watch itself ends when they are too late.
    return await untilOver(parts, caller, listen, Infinity, look(true));
  } finally {
    watch.close();
  }
}

export function isRowOver({ activity }: WaitRow): boolean {
  return OVER.includes(activity) || activity === MISSING;
}

function withoutConclusion({ result: _result, status: _status, ...row }: WaitRow): WaitRow {
  return row;
}

/** What this paihuo has about a session that somebody asks for. */
interface Known {
  readonly asked: string;
  /** The full sid. Null if it is none of ours. */
  readonly sid: string | null;
  readonly target: JsonValue | undefined;
}

function knownOf({ store }: WaitParts, asked: string): Known {
  const sid = sidOf(store, asked);
  const known = store.get(asked) ?? (sid === null ? undefined : store.get(sid));
  return { asked, sid, target: isTruthy(known?.get("target")) ? known?.get("target") : undefined };
}

interface RowPlace {
  /** Null if its row never changes, or only the watch knows it. */
  readonly sid: string | null;
  readonly rowNow: (watch: NodeWatch) => WaitRow;
}

/** Where its row comes from. */
function placeOf({ store, island }: WaitParts, { asked, sid, target }: Known, place: Place): RowPlace {
  if (isRoute(place)) return { sid: null, rowNow: (watch) => farRow(watch.row(asked), target) };
  if (place === null && sid !== null) return { sid, rowNow: () => rowNow(store, sid, asked, target) };
  const row = rowOfTrouble(asked, target, place ?? sidProblem(store, asked) ?? island.sessions());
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
export async function untilOver<T = Answer>(
  parts: Pick<WaitParts, "store" | "clock" | "ending">,
  { gone }: Caller,
  listen: Listen,
  timeout: number,
  look: () => Look<T>,
): Promise<T | Answer> {
  const { store, clock, ending } = parts;
  const end = clock.now() + timeout * 1000;
  for (;;) {
    let seen = look();
    if (seen.isOver) {
      await store.saved().catch(() => undefined); // The writer has told why.
      seen = look(); // The next turn may have begun meanwhile.
    }
    gone.throwIfAborted(); // Not earlier: from here on to news() nothing can come in between.
    if (seen.isOver || clock.now() >= end) return seen.answer();
    if (ending.aborted) return refusal(503, "paihuo is stopping");
    await news(clock, listen, [gone, ending], end - clock.now());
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
