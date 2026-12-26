/**
 * What the entry of a session means: who runs it, what it is doing, its row in a list.
 *
 * Entries may be from any version since the first one, or from somebody with an editor. Fields
 * may be missing or of another type, and then they mean what they mean in paihuo.py.
 */

import { createdSeconds } from "../os/clock.ts";
import { isJsonList, isJsonObject, isTruthy, pythonStr } from "../os/json.ts";
import type { JsonValue, Writable } from "../os/json.ts";
import { countCharacters, firstCharacters, strip, stripEnd } from "../os/text.ts";
import { refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import type { Entry } from "./frozen.ts";
import type { Store } from "./store.ts";

const PREVIEW_MAX = 80;
const SHORT_SID = 6;
// An entry may look like two of them. Then the first one counts.
const KINDS = ["cli", "a2a", "grokbot", "gemini", "doubao", "acp"] as const;
const STAMP = /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$/;

export type Kind = (typeof KINDS)[number];
/** `createdAt` is there if it is a row of a session, of whatever type an odd entry has it. */
export type Row = { readonly createdAt?: JsonValue; readonly [name: string]: Writable | undefined };

/** Whether a session is of this kind; it may look like one of another kind, too. */
export function isKind(entry: Entry | undefined, kind: Kind): boolean {
  if (entry?.get("kind") === kind) return true;
  const target = entry?.get("target");
  // A session with a remote agent has always had its kind.
  return kind !== "a2a" && typeof target === "string" && target.startsWith(`${kind}:`);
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

/** The first kind of which only one session fits. */
export function kindOfSid(store: Store, sid: string): Kind | null {
  const kinds = ["acp", ...KINDS] as const; // Here paihuo.py asks for this one first.
  return kinds.find((kind) => onlyOne(store, sid, (entry) => isKind(entry, kind)) !== null) ?? null;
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
  return fitsSome ? refusal(409, "ambiguous sid") : refusal(404, "sid not found");
}

/** What a session is doing. Its conclusion is null as long as there is none. */
export function stateOf(entry: Entry): { readonly activity: JsonValue; readonly result: JsonValue } {
  const activity = orElse(entry.get("activity"), "done");
  return { activity, result: activity === "processing" ? null : (entry.get("result") ?? null) };
}

/** What goes with every session: two numbers, and `attention` if it needs something. */
export function detailsOf(entry: Entry | undefined): Row {
  const attention = entry?.get("attention") ?? null;
  return {
    duration_sec: entry?.get("duration_sec") ?? null,
    process_exit_code: entry?.get("process_exit_code") ?? null,
    ...(needsSomething(attention) ? { attention } : {}),
  };
}

/** The row of a session in a list. */
export function rowOf(sid: string, entry: Entry): Row {
  const kind = kindOf(entry) ?? "acp";
  const target = entry.get("target") ?? null;
  const { activity, result } = stateOf(entry);
  const folder = pythonStr(orElse(entry.get("folder"), ""));
  return {
    sid,
    agent: orElse(target, kind),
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

/** How many turns an A2A client has had with a session; 0 if none has begun it. */
export function inboundTurns(entry: Entry): number {
  const inbound = entry.get("inbound");
  const turns = isJsonObject(inbound) ? inbound.get("turns") : undefined;
  return isJsonList(turns) ? turns.length : 0;
}

/** `value or other` in Python. */
function orElse(value: JsonValue | undefined, other: JsonValue): JsonValue {
  return isTruthy(value) ? (value ?? null) : other;
}
