/**
 * The turns that an A2A client has had with a session: each of them is a task of its own there.
 *
 * What has become of a turn is settled when it ends. Later the session goes on, but a task that is
 * over never changes again, and it keeps its own log.
 */

import type { Clock } from "../os/clock.ts";
import { isJsonList, isJsonObject, isTruthy, pythonStr } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { resultOf, strip } from "../os/text.ts";
import { A2A_STATES } from "./a2a-protocol.ts";
import type { A2aState } from "./a2a-protocol.ts";
import { STOPPED, commandConclusion, extractOf } from "./conclusion.ts";
import { withFields } from "./frozen.ts";
import type { Entry, Fields } from "./frozen.ts";
import type { Logs } from "./logs.ts";
import { isKind } from "./session.ts";
import type { Store } from "./store.ts";

const WORKING = "working";

/** What an A2A client knows a session by. */
export interface Context {
  /** The name that the client has given the conversation, or has got from us. */
  readonly context: string;
  /** What it should know about the first task, if there is something. */
  readonly note: string | null;
}

/** One turn as the entry has it. */
export interface InboundTurn {
  readonly state: A2aState;
  readonly result: string;
  /** When it has begun or ended. */
  readonly changed: string;
  /** How long its log was at the end; what came later is no part of it. Infinity if nobody has looked. */
  readonly size: number;
  /** Where its conclusion was, as the config said then. */
  readonly extract: JsonValue | undefined;
}

/** What an agent has said in one turn. `cut` says that there was more before it than anybody reads. */
export interface InboundText {
  readonly text: string;
  readonly cut: boolean;
}

/** The turns in an entry, the oldest first; none if no A2A client has begun it. */
export function inboundTurns(entry: Entry | undefined): readonly JsonValue[] {
  const inbound = entry?.get("inbound");
  const turns = isJsonObject(inbound) ? inbound.get("turns") : undefined;
  return isJsonList(turns) ? turns : [];
}

/** The turn with this number; the first one is 1. Undefined if there is none, or if nobody knows what it means. */
export function inboundTurn(entry: Entry | undefined, number: number): InboundTurn | undefined {
  const turn = inboundTurns(entry)[number - 1];
  if (!isJsonObject(turn)) return undefined;
  const [state, changed, size] = [A2A_STATES.find((name) => name === turn.get("state")), turn.get("changed"), turn.get("size")];
  if (state === undefined || typeof changed !== "string") return undefined;
  const extract = turn.has("extract") ? turn.get("extract") : entry?.get("extract");
  return { state, result: textOf(turn.get("result")), changed, size: typeof size === "number" ? size : Infinity, extract };
}

/** The context of a session; undefined if no A2A client has begun it. */
export function contextOf(entry: Entry | undefined): Context | undefined {
  const inbound = entry?.get("inbound");
  const context = isJsonObject(inbound) ? inbound.get("context") : undefined;
  if (!isJsonObject(inbound) || typeof context !== "string" || inboundTurns(entry).length === 0) return undefined;
  const note = inbound.get("note");
  return { context, note: typeof note === "string" && note !== "" ? note : null };
}

/** The field for the entry of a session that such a client begins, with its first turn. */
export function inboundField({ context, note }: Context, clock: Clock): JsonObject {
  const turn = asObject({ state: WORKING, result: "", changed: stampOf(clock) });
  return asObject({ context, ...(note === null ? {} : { note }), turns: [turn] });
}

/**
 * What the agent has said in a turn that is over, without the JSON around it. Call it in the queue
 * of the session: when its next turn begins, its log gets another name.
 */
export async function inboundText(sid: string, number: number, { size, extract: how }: InboundTurn, now: Entry | undefined, logs: Logs): Promise<InboundText> {
  const kept = keptName(sid, number);
  const isKept = await logs.has(kept);
  // Without a log there was nothing to set aside. What is there now is from a later turn.
  if (!isKept && number < inboundTurns(now).length) return { text: "", cut: false };
  const { text, cut } = await logs.readFirst(isKept ? kept : sid, size);
  const extract = extractOf(how);
  const words = extract?.kind === "json-field" ? await commandConclusion(text, extract) : null;
  return { text: strip(words ?? text), cut: cut && words === null };
}

/** What changes in an entry, and with it the list of these turns if one begins or ends. */
export async function withInbound(
  sid: string,
  entry: Entry | undefined,
  fields: Fields,
  logs: Logs,
  clock: Clock,
): Promise<Fields> {
  const inbound = entry?.get("inbound");
  if (!("activity" in fields) || !isJsonObject(inbound) || !isJsonList(inbound.get("turns"))) return fields;
  const turns = inboundTurns(entry);
  const after = withFields(entry, fields);
  const state = await stateAfter(sid, after, turns, logs);
  const turn = { state, result: textOf(after.get("result")), changed: stampOf(clock) };
  if (state === WORKING) return { ...fields, inbound: withTurns(inbound, [...turns, asObject(turn)]) };
  if (!isAtWork(turns)) return fields; // One that was over already stays as it is.
  const ended = { ...turn, size: await logs.size(sid), extract: after.get("extract") ?? null };
  return { ...fields, inbound: withTurns(inbound, [...turns.slice(0, -1), asObject(ended)]) };
}

/** What the entry of a session says after a mistake of ours. It needs nothing that could go wrong too, or a client would wait for ever. */
export function afterMistake(entry: Entry | undefined, clock: Clock): Fields {
  const [result, inbound, turns] = ["FAIL internal error", entry?.get("inbound"), inboundTurns(entry)];
  const fields = { activity: "failed", result, expired: true, settled: true };
  if (!isJsonObject(inbound) || !isAtWork(turns)) return fields;
  return { ...fields, inbound: withTurns(inbound, [...turns.slice(0, -1), asObject({ state: "failed", result, changed: stampOf(clock) })]) };
}

/** Whether the last of these turns still runs. */
function isAtWork(turns: readonly JsonValue[]): boolean {
  const last = turns.at(-1);
  return isJsonObject(last) && last.get("state") === WORKING;
}

/**
 * Records the begin of the next turn. For an A2A client the log of the last one is kept under
 * another name; if the disk refuses the turn, all is as before.
 */
export async function recordNextTurn(
  { store, logs, clock }: { readonly store: Store; readonly logs: Logs; readonly clock: Clock },
  sid: string,
  entry: Entry,
  fields: Fields,
): Promise<void> {
  const number = inboundTurns(entry).length;
  await logs.prepare();
  // Before the entry has the next turn: after a crash in between, nobody would find it any more.
  const isKept = number > 0 && (await logs.keep(sid, number));
  try {
    await store.record(sid, "begin", await withInbound(sid, entry, fields, logs, clock));
  } catch (error) {
    if (isKept) await logs.putBack(sid, number);
    throw error;
  }
}

/** What the change says about the latest turn, in the words of A2A. */
async function stateAfter(sid: string, entry: Entry, turns: readonly JsonValue[], logs: Logs): Promise<A2aState> {
  const [activity, result] = [entry.get("activity"), textOf(entry.get("result"))];
  const isCommand = isKind(entry, "cli");
  if (activity === "processing") return WORKING;
  if (activity === "failed") return "failed";
  // The turn of an ACP agent that comes to its own end is "waiting_for_input".
  if (result === STOPPED || (activity === "done" && !isCommand)) return "canceled";
  // A command may well succeed and still end with a line like "FAIL: 0".
  const isFailure = result.startsWith("FAIL") && (!isCommand || (await saysFail(sid, entry, turns.length, logs)));
  return isFailure ? "failed" : "completed";
}

/** Whether the agent itself has said RESULT: FAIL in its latest turn. */
async function saysFail(sid: string, entry: Entry, turn: number, logs: Logs): Promise<boolean> {
  try {
    const kept = keptName(sid, turn); // Set aside, because the next turn could not be recorded.
    const text = await logs.read((await logs.has(kept)) ? kept : sid);
    const extract = extractOf(entry.get("extract"));
    const words = extract?.kind === "json-field" ? await commandConclusion(text, extract) : null;
    return resultOf(strip(words ?? text))?.startsWith("FAIL") ?? false;
  } catch {
    return false; // Without its log nobody can say that it has failed.
  }
}

/** Under which Logs.keep() sets the log of a turn aside. */
function keptName(sid: string, number: number): string {
  return `${sid}.${number}`;
}

function stampOf(clock: Clock): string {
  return new Date(clock.date()).toISOString();
}

function withTurns(inbound: JsonObject, turns: readonly JsonValue[]): JsonObject {
  return withFields(inbound, { turns });
}

function asObject(turn: Fields): JsonObject {
  return new Map(Object.entries(turn));
}

/** What `str(value or "")` is in Python. */
function textOf(value: JsonValue | undefined): string {
  return isTruthy(value) ? pythonStr(value ?? null) : "";
}
