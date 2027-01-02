/**
 * Waits for the end of turns, on this machine, on others and in Vibe Island, also for all of them at
 * once.
 *
 * Of our own the Store tells. Nodes are asked again and again, see node-waits.ts, and Vibe Island is
 * asked every few seconds, see island-watch.ts. It comes first, as in paihuo.py: if it cannot say
 * what its sessions do, a wait for one or for a run is over at once.
 */

import { unlessEnded } from "../os/clock.ts";
import { isTruthy } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { refusal } from "./answer.ts";
import type { Answer, Caller } from "./answer.ts";
import { concluded } from "./elsewhere.ts";
import type { Entry } from "./frozen.ts";
import type { Island } from "./island.ts";
import { IslandRows } from "./island-rows.ts";
import { IslandWatch, askedByOne } from "./island-watch.ts";
import { isRoute } from "./node-sessions.ts";
import type { NodeSessions, Place } from "./node-sessions.ts";
import type { NodeWatch } from "./node-waits.ts";
import { SECOND_HOP } from "./nodes.ts";
import type { Route } from "./nodes.ts";
import { NOT_FOUND, detailsOf, entryNow, isOnNode, isWaitOver, orElse, sidOf, sidProblem, stateOf } from "./session.ts";
import { MISSING, countsOf, isRowOver, isTurnOver, summaryOf, turnsStillRunning } from "./summary.ts";
import type { WaitRow } from "./summary.ts";
import { changesOf, untilOver } from "./until-over.ts";
import type { Asked, Listen, Look, UntilParts } from "./until-over.ts";
import { farRow, rowNow, rowOfTrouble } from "./wait-rows.ts";

/** Seconds. Whoever wants to wait for longer asks again. */
export const WAIT_MAX_SEC = 600;
/** Of one wait. */
export const SIDS_MAX = 32;

/** `timeout` is in seconds. No name has spaces around it. */
export type WaitQuestion =
  | { readonly sid: string; readonly timeout: number; readonly attention?: boolean }
  /** With `summary`, each row has the conclusion too. */
  | { readonly sids: readonly string[]; readonly timeout: number; readonly summary: boolean; readonly attention?: boolean }
  /** Null for what is usual: a summary for a batch, and none for other runs. */
  | { readonly run: string; readonly timeout: number; readonly summary: boolean | null; readonly attention?: boolean };

export interface WaitParts extends UntilParts {
  readonly island: Island;
  readonly far: NodeSessions;
}

/** Throws the reason of `caller.gone` as soon as that is aborted. */
export async function wait(parts: WaitParts, caller: Caller, question: WaitQuestion): Promise<Answer> {
  const onAttention = question.attention === true;
  if ("sid" in question) return waitForOne(parts, caller, question.sid, question.timeout, onAttention);
  const { timeout, summary } = question;
  if ("sids" in question) return waitForSeveral(parts, caller, question.sids, timeout, summary === true, onAttention);
  const { run } = question;
  const sids = parts.store.run(run);
  if (sids.length === 0) return refusal(404, "run not found");
  if (summary !== true) return waitForRun(parts, caller, run, sids, timeout, onAttention);
  const { status, body } = await waitForSeveral(parts, caller, sids, timeout, true, onAttention);
  return status === 200 ? { status, body: { ...body, run } } : { status, body };
}

async function waitForOne(parts: WaitParts, caller: Caller, asked: string, timeout: number, onAttention: boolean): Promise<Answer> {
  const { store, far } = parts;
  const elsewhere = (await far.wait(caller, asked, timeout)) ?? sidProblem(store, asked);
  if (elsewhere !== null) return elsewhere;
  const sid = sidOf(store, asked);
  if (sid === null) return waitForIsland(parts, caller, asked, timeout, onAttention);
  return untilOver(parts, caller, changesOf(store, [sid]), timeout, () => {
    const entry = entryNow(store, sid);
    if (entry === undefined) return { isOver: true, answer: () => refusal(404, NOT_FOUND) };
    return lookAt(sid, entry, onAttention);
  });
}

function waitForIsland(parts: WaitParts, caller: Caller, asked: string, timeout: number, onAttention: boolean): Promise<Answer> {
  const watch = new IslandWatch(parts, [asked]);
  return untilOver(parts, caller, () => () => undefined, timeout, () => {
    const row = watch.rowOf(asked);
    if (row === null) return { isOver: true, answer: () => refusal(404, NOT_FOUND) };
    return lookAt(row.get("sid") ?? asked, row, onAttention);
  }, askedByOne(watch));
}

function lookAt(sid: JsonValue, entry: Entry, onAttention: boolean): Look {
  const activity = waitActivity(entry);
  const details = detailsOf(entry);
  const isOver = isWaitOver(activity, details.attention, onAttention);
  const body = { sid, activity, timed_out: !isTurnOver(activity), ...details };
  return { isOver, answer: () => ({ status: 200, body }) };
}

/** As lookup_session / recorded_state in paihuo.py; Island may still have `"activity": null`. */
function waitActivity(entry: Entry): JsonValue {
  if (!entry.has("activity")) return stateOf(entry).activity;
  const raw = entry.get("activity");
  if (raw === null || raw === undefined) return null;
  return isTruthy(raw) ? raw : orElse(raw, "done");
}

/** Where the sessions of a wait are. */
interface Places {
  /** The full sids of those on this machine. */
  readonly ours: readonly string[];
  /** Those on nodes, or on one that is not there any more. */
  readonly onNodes: ReadonlyMap<string, Place>;
  /** For those in Vibe Island; null if there are none. */
  readonly island: Asked | null;
}

/** For a run that is no batch, without conclusions: the rows say only what the sessions do. */
async function waitForRun(parts: WaitParts, caller: Caller, run: string, sids: readonly string[], timeout: number, onAttention: boolean): Promise<Answer> {
  const { store, far, clock } = parts;
  const end = clock.now() + timeout * 1000;
  // One on a node may look like one of ours.
  const places = sids.map((asked) => ({ asked, isFar: isOnNode(store.get(asked)), sid: sidOf(store, asked) }));
  const away = places.filter(({ isFar }) => isFar).map(({ asked }) => asked);
  if (caller.hop && away.length > 0) return SECOND_HOP;
  const others = places.filter(({ isFar, sid }) => !isFar && sid === null).map(({ asked }) => asked);
  const watch = new IslandWatch(parts, others);
  const rowOf = ({ asked, isFar, sid }: (typeof places)[number], nodes: NodeWatch): WaitRow => {
    if (isFar) return nodes.row(asked);
    if (sid === null) return { sid: asked, activity: watch.activityOf(asked), ...detailsOf(watch.rowOf(asked) ?? undefined) };
    const entry = entryNow(store, sid);
    return { sid: asked, activity: entry === undefined ? MISSING : stateOf(entry).activity, ...detailsOf(entry) };
  };
  const ours = places.flatMap(({ isFar, sid }) => (isFar || sid === null ? [] : [sid]));
  const onNodes = zipped(away, await far.placesOf(away, false));
  const found = await untilAllOver(parts, caller, { ours, onNodes, island: others.length === 0 ? null : askedByOne(watch) }, end, (nodes) => {
    return places.map((place) => rowOf(place, nodes));
  }, onAttention);
  return "status" in found ? found : { status: 200, body: { run, sessions: found.rows, timed_out: turnsStillRunning(found.rows) } };
}

/** Trouble with one session does not hide the others: its row tells of it. */
async function waitForSeveral(parts: WaitParts, caller: Caller, asked: readonly string[], timeout: number, summary: boolean, onAttention: boolean): Promise<Answer> {
  if (asked.length > SIDS_MAX) return refusal(400, `at most ${SIDS_MAX} sids allowed`);
  const [sids, end] = [[...new Set(asked)], parts.clock.now() + timeout * 1000];
  const known = sids.map((sid) => knownOf(parts, sid)); // As it is now: a session may go or begin while nodes.json is read.
  const places = await parts.far.placesOf(sids, caller.hop);
  if (places.includes(SECOND_HOP)) return SECOND_HOP;
  const island = new IslandRows(parts);
  const rows = known.map((one, n) => placeOf(parts, island, one, places[n] ?? null));
  const ours = rows.flatMap(({ sid }) => sid ?? []);
  const onNodes = zipped(sids, places.map((place) => (isRoute(place) ? place : undefined)));
  const found = await untilAllOver(parts, caller, { ours, onNodes, island }, end, (nodes) => rows.map(({ rowNow }) => rowNow(nodes)), onAttention);
  if ("status" in found) return found;
  const timed_out = turnsStillRunning(found.rows);
  if (!summary) return { status: 200, body: { sessions: found.rows.map(withoutConclusion), timed_out } };
  const sessions = await withConclusions(parts, caller, found.rows, rows);
  return { status: 200, body: { sessions, timed_out, counts: countsOf(sessions), summary: summaryOf(sessions) } };
}

/** Each name with its value; those without one are left out. */
function zipped<T>(names: readonly string[], values: readonly (T | undefined)[]): ReadonlyMap<string, T> {
  return new Map(names.flatMap((name, n) => (values[n] === undefined ? [] : [[name, values[n]] as const])));
}

/** All rows of one moment. */
interface Rows {
  readonly rows: readonly WaitRow[];
  readonly isOver: boolean;
}

/** Until all rows are over or the time is up; `end` is by the clock. An answer if nobody can wait any longer. */
async function untilAllOver(
  parts: WaitParts,
  caller: Caller,
  { ours, onNodes, island }: Places,
  end: number,
  rowsNow: (nodes: NodeWatch) => readonly WaitRow[],
  onAttention: boolean,
): Promise<Rows | Answer> {
  const changes = changesOf(parts.store, ours);
  const left = (): number => Math.max(0, end - parts.clock.now()) / 1000;
  let nodes = null as NodeWatch | null;
  /** The nodes are asked as soon as Vibe Island has answered, and then for a second at least. */
  const watch = (): NodeWatch => (nodes ??= parts.far.watch(onNodes, left(), onAttention));
  const listen: Listen = (wake) => {
    const offs = [changes(wake), watch().on(wake)];
    return () => offs.forEach((off) => off());
  };
  const look = (isLate: boolean) => (): Look<Rows> => {
    const rows = rowsNow(watch());
    const isOver = rows.every((row) => isRowOver(row, onAttention));
    return { isOver: isOver || (isLate && !watch().isOpen), answer: () => ({ rows, isOver }) };
  };
  try {
    const found = await untilOver(parts, caller, listen, left(), look(false), island);
    if ("status" in found || found.isOver || !watch().isOpen) return found;
    // The last answers of the nodes may be on their way. The watch itself ends when they are too late.
    return await untilOver(parts, caller, listen, Infinity, look(true));
  } finally {
    nodes?.close();
  }
}

/** The same rows, with the conclusions of the turns that are over elsewhere: there they still are. */
async function withConclusions({ far, island, ending }: WaitParts, caller: Caller, rows: readonly WaitRow[], places: readonly RowPlace[]): Promise<readonly WaitRow[]> {
  const { gone } = caller;
  const over = rows.flatMap((row, n) => (isTurnOver(row["activity"]) ? [{ row, ...places[n] }] : []));
  const onNodes = over.flatMap(({ row, route }) => (route === undefined ? [] : [{ row, route }]));
  const inIsland = over.filter(({ row, isInIsland }) => isInIsland === true && row["error"] === undefined);
  const asked = Promise.all([
    far.conclusions(caller, onNodes.map(({ route }) => route)),
    island.conclusions(inIsland.map(({ row }) => String(row["sid"])), [gone, ending]),
  ]);
  const fetched = (await unlessEnded([gone], asked))?.flat() ?? [];
  gone.throwIfAborted();
  const found = new Map([...onNodes, ...inIsland].map(({ row }, n) => [row, fetched[n]]));
  return rows.map((row) => {
    const conclusion = found.get(row);
    return conclusion === undefined ? row : concluded(row, conclusion);
  });
}

function withoutConclusion({ result: _result, status: _status, ...row }: WaitRow): WaitRow {
  return row;
}

/** What this paihuo has about a session that somebody asks for. */
interface Known {
  readonly asked: string;
  /** The full sid. Null if it is none of ours. */
  readonly sid: string | null;
  /** The answer if that is because nobody knows it, or because it may be one of several. */
  readonly problem: Answer | null;
  readonly target: JsonValue | undefined;
}

function knownOf({ store }: WaitParts, asked: string): Known {
  const sid = sidOf(store, asked);
  const known = store.get(asked) ?? (sid === null ? undefined : store.get(sid));
  return { asked, sid, problem: sidProblem(store, asked), target: isTruthy(known?.get("target")) ? known?.get("target") : undefined };
}

/** Where a row comes from. If it never changes, there is nothing but the row. */
interface RowPlace {
  /** The full sid of a session of ours. */
  readonly sid?: string;
  readonly route?: Route;
  readonly isInIsland?: boolean;
  readonly rowNow: (nodes: NodeWatch) => WaitRow;
}

function placeOf({ store }: WaitParts, island: IslandRows, known: Known, place: Place): RowPlace {
  const { asked, sid, target } = known;
  if (isRoute(place)) return { route: place, rowNow: (nodes) => farRow(nodes.row(asked), target) };
  const problem = place ?? known.problem;
  if (problem !== null) {
    const row = rowOfTrouble(asked, target, problem);
    return { rowNow: () => row };
  }
  if (sid === null) return { isInIsland: true, rowNow: island.add(asked, target) };
  return { sid, rowNow: () => rowNow(store, sid, asked, target) };
}
