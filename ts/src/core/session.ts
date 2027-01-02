/**
 * What the entry of a session means: who runs it, what it is doing, its row in a list.
 *
 * Entries may be from any version since the first one, or from somebody with an editor. Fields
 * may be missing or of another type, and then they mean what they mean in paihuo.py.
 */

import { createdSeconds, spentSeconds } from "../os/clock.ts";
import { Float, isJsonObject, isTruthy, pythonStr } from "../os/json.ts";
import type { JsonValue, Writable } from "../os/json.ts";
import { countCharacters, firstCharacters, strip, stripEnd } from "../os/text.ts";
import { refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { withFields } from "./frozen.ts";
import type { Entry } from "./frozen.ts";
import type { Store } from "./store.ts";
import { ACTIVITY, ATTENTION } from "./waiting-approval.ts";

const TURN_OVER: readonly (JsonValue | undefined)[] = ["waiting_for_input", "done", "failed"];

const PREVIEW_MAX = 80;
const SHORT_SID = 6;
// An entry may look like two of them. Then the first one counts.
const KINDS = ["cli", "a2a", "grokbot", "gemini", "doubao", "acp"] as const;
/** Targets that were a part of paihuo and are plugins now. Old sessions count by kind only. */
export const MOVED = ["grokbot", "gemini", "doubao"] as const;
export const NOT_FOUND = "sid not found";
const STAMP = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/;

export type Kind = (typeof KINDS)[number];
/** `createdAt` is there if it is a row of a session, of whatever type an odd entry has it. */
export type Row = { readonly createdAt?: JsonValue; readonly [name: string]: Writable | undefined };

export interface Details {
  readonly duration_sec: JsonValue;
  readonly process_exit_code: JsonValue;
  readonly attention?: JsonValue;
  readonly waiting?: JsonValue;
}

export function isMoved(kind: string): boolean {
  return MOVED.some((other) => other === kind);
}

/** Whether a session is of this kind; it may look like one of another kind, too. */
export function isKind(entry: Entry | undefined, kind: Kind): boolean {
  if (entry?.get("kind") === kind) return true;
  const target = entry?.get("target");
  // A session with a remote agent has always had its kind, and a moved target counts by kind only.
  return kind !== "a2a" && !isMoved(kind) && typeof target === "string" && target.startsWith(`${kind}:`);
}

/** Null for a session that lives elsewhere: in Vibe Island, or on a node. */
export function kindOf(entry: Entry | undefined): Kind | null {
  return KINDS.find((kind) => isKind(entry, kind)) ?? null;
}

/** A session that this paihuo started on another machine. */
export function isOnNode(entry: Entry | undefined): boolean {
  return typeof entry?.get("node") === "string";
}

/** The full sid of a session of ours, or null. Its first characters do if they fit only one. */
export function sidOf(store: Store, sid: string): string | null {
  return onlyOne(store, sid, (entry) => kindOf(entry) !== null);
}

/** A session of ours by its full sid, and the kind that has it. */
export interface Found {
  readonly kind: Kind;
  readonly sid: string;
}

/** The session of the first kind of which only one fits. */
export function sessionOf(store: Store, asked: string): Found | null {
  // Here paihuo.py asks for ACP first, and for sessions of moved targets last.
  for (const kind of ["acp", "cli", "a2a", ...MOVED] as const) {
    const sid = onlyOne(store, asked, (entry) => isKind(entry, kind));
    if (sid !== null) return { kind, sid };
  }
  return null;
}

function onlyOne(store: Store, sid: string, isWanted: (entry: Entry | undefined) => boolean): string | null {
  if (isWanted(store.get(sid))) return sid;
  if (countCharacters(sid) < SHORT_SID) return null;
  const [found, ...others] = store.sids().filter((other) => other.startsWith(sid) && isWanted(store.get(other)));
  return others.length === 0 ? (found ?? null) : null;
}

/** The answer to a sid that looks like ours but is none, or fits several; null for all others. */
export function sidProblem(store: Store, sid: string): Answer | null {
  if (!KINDS.some((kind) => sid.startsWith(`${kind}-`)) || sidOf(store, sid) !== null) return null;
  const fitsSome = countCharacters(sid) >= SHORT_SID && store.sids().some((other) => other.startsWith(sid));
  return fitsSome ? refusal(409, "ambiguous sid") : refusal(404, NOT_FOUND);
}

/** For a sid that begins with no node of nodes.json: whether it is a session on one that was there. */
export function nodeProblem(store: Store, sid: string): Answer | null {
  if (!sid.includes("/")) return null;
  const isThere = store.entries().some(([key, entry]) => isOnNode(entry) && key.startsWith(sid));
  return isThere ? refusal(410, "node is gone") : null;
}

/**
 * The entry of a session for an answer. While a turn runs and nobody has said how long it has
 * taken, that is the time since it began: `duration_sec` has to be null or missing until then.
 */
export function entryNow(store: Store, sid: string): Entry | undefined {
  const entry = store.get(sid);
  const spent = store.spent(sid);
  if (entry === undefined || spent === null) return entry;
  const time = { duration_sec: new Float(spentSeconds(spent)) };
  // What the entry says is still from its last turn.
  if (store.isPreparing(sid)) return withFields(entry, { activity: "processing", process_exit_code: null, ...time });
  return (entry.get("duration_sec") ?? null) === null ? withFields(entry, time) : entry;
}

/** What a session is doing. Its conclusion is null as long as there is none. */
export function stateOf(entry: Entry): { readonly activity: JsonValue; readonly result: JsonValue } {
  const activity = orElse(entry.get("activity"), "done");
  return { activity, result: activity === "processing" ? null : (entry.get("result") ?? null) };
}

/** What goes with every session: two numbers, and `attention` if it needs something. */
export function detailsOf(entry: Entry | undefined): Details {
  const raw = entry?.get("attention") ?? null;
  const activity = entry?.get("activity");
  const attention = raw === ATTENTION && activity !== ACTIVITY ? null : raw;
  const waiting = entry?.get("waiting") ?? null;
  const showWaiting = activity === ACTIVITY && (waiting instanceof Map ? waiting.size > 0 : hasWaiting(waiting));
  return {
    duration_sec: entry?.get("duration_sec") ?? null,
    process_exit_code: entry?.get("process_exit_code") ?? null,
    ...(needsSomething(attention) ? { attention } : {}),
    ...(showWaiting ? { waiting } : {}),
  };
}

function hasWaiting(value: JsonValue | null): boolean {
  return isJsonObject(value) && isTruthy(value.get("message"));
}

/** Who runs a session, for a list: its target. A very old entry may have none. */
export function agentOf(entry: Entry): JsonValue {
  return orElse(entry.get("target"), kindOf(entry) ?? "acp");
}

/** The row of a session in a list. */
export function rowOf(sid: string, entry: Entry): Row {
  const kind = kindOf(entry) ?? "acp";
  const target = entry.get("target") ?? null;
  const { activity, result } = stateOf(entry);
  const folder = pythonStr(orElse(entry.get("folder"), ""));
  return {
    sid,
    agent: agentOf(entry),
    activity,
    attention: orElse(entry.get("attention"), ""),
    project: stripEnd(folder, "/").split("/").at(-1) ?? "",
    preview: { user: firstCharacters(pythonStr(orElse(entry.get("preview"), "")), PREVIEW_MAX) },
    createdAt: entry.get("at") ?? null,
    mine: true,
    kind,
    target,
    result: orElse(result, ""),
    ...detailsOf(entry),
  };
}

/** The rows of all sessions of ours that are not archived, the newest first. */
export function rowsOf(store: Store): Row[] {
  const ours = store.entries().filter(([, entry]) => kindOf(entry) !== null && !isTruthy(entry.get("archived")));
  // The registry is in starting order, and its times have whole seconds only.
  return newestFirst(ours.toReversed().map(([sid, entry]) => rowOf(sid, entryNow(store, sid) ?? entry)));
}

/** Whether a wait should end; `onAttention` is the query flag (Section 9.1). */
export function isWaitOver(activity: JsonValue | undefined, attention: JsonValue | undefined, onAttention: boolean): boolean {
  if (TURN_OVER.includes(activity)) return true;
  return onAttention && needsSomething(attention);
}

/** Whether the `attention` of a row says anything. */
export function needsSomething(attention: Writable | undefined): boolean {
  if (attention === null || attention === undefined) return false;
  if (typeof attention === "string") return strip(attention) !== "";
  if (attention instanceof Map) return attention.size > 0;
  return !Array.isArray(attention) || attention.length > 0;
}

/** Rows without a time that can be read keep their order and come last. */
export function newestFirst<T extends Row>(rows: readonly T[]): T[] {
  const timed = rows.map((row) => ({ row, at: createdSeconds(row.createdAt) ?? -Infinity }));
  return timed.sort((a, b) => (a.at === b.at ? 0 : b.at - a.at)).map(({ row }) => row);
}

/** When a session has begun, in seconds since 1970. Null if nobody knows. */
export function begunSeconds(entry: Entry): number | null {
  const at = entry.get("at");
  return typeof at === "string" && STAMP.test(at) ? createdSeconds(at) : null;
}

/** `value or other` in Python. */
export function orElse(value: JsonValue | undefined, other: JsonValue): JsonValue {
  return isTruthy(value) ? (value ?? null) : other;
}
