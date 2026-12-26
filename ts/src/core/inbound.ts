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
import { STOPPED, commandConclusion, extractOf } from "./conclusion.ts";
import { withFields } from "./frozen.ts";
import type { Entry, Fields } from "./frozen.ts";
import type { Logs } from "./logs.ts";
import { isKind } from "./session.ts";
import type { Store } from "./store.ts";

const WORKING = "working";

/** The turns in an entry, the oldest first; none if no A2A client has begun it. */
export function inboundTurns(entry: Entry | undefined): readonly JsonValue[] {
  const inbound = entry?.get("inbound");
  const turns = isJsonObject(inbound) ? inbound.get("turns") : undefined;
  return isJsonList(turns) ? turns : [];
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
  const [turns, last] = [inboundTurns(entry), inboundTurns(entry).at(-1)];
  const after = withFields(entry, fields);
  const state = await stateAfter(sid, after, turns, logs);
  const turn = { state, result: textOf(after.get("result")), changed: new Date(clock.date()).toISOString() };
  if (state === WORKING) return { ...fields, inbound: withTurns(inbound, [...turns, asObject(turn)]) };
  // One that was over already stays as it is.
  if (!isJsonObject(last) || last.get("state") !== WORKING) return fields;
  const ended = { ...turn, size: await logs.size(sid), extract: after.get("extract") ?? null };
  return { ...fields, inbound: withTurns(inbound, [...turns.slice(0, -1), asObject(ended)]) };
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
async function stateAfter(sid: string, entry: Entry, turns: readonly JsonValue[], logs: Logs): Promise<string> {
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
    const kept = `${sid}.${turn}`; // Set aside, because the next turn could not be recorded.
    const text = await logs.read((await logs.has(kept)) ? kept : sid);
    const extract = extractOf(entry.get("extract"));
    const words = extract?.kind === "json-field" ? await commandConclusion(text, extract) : null;
    return resultOf(strip(words ?? text))?.startsWith("FAIL") ?? false;
  } catch {
    return false; // Without its log nobody can say that it has failed.
  }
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
