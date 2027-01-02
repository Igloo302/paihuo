/** The rows of a wait for several sessions. Each has the conclusion of its session too, as far as somebody knows it. */

import type { JsonValue } from "../os/json.ts";
import { textOf } from "../os/loose.ts";
import { refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import type { Entry } from "./frozen.ts";
import { NOT_FOUND, agentOf, detailsOf, entryNow, stateOf } from "./session.ts";
import type { Store } from "./store.ts";
import { MISSING, conclusionIn, statusOf } from "./summary.ts";
import type { WaitRow } from "./summary.ts";

/** The row of a session of ours. If it is gone, `asked` and `target` are all that is known of it. */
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

/** For a session about which nobody can be asked, and why. */
export function rowOfTrouble(sid: string, target: JsonValue | undefined, { status, body }: Answer): WaitRow {
  const error = String(body["error"]);
  const activity = status === 404 ? MISSING : "failed";
  return { sid, activity, ...detailsOf(undefined), target, error, result: conclusionIn(`FAIL ${error}`), status: "failed" };
}

/** For one on another machine, from what the watch says of it. Nobody has asked for its conclusion yet. */
export function farRow({ sid, activity = null, duration_sec, process_exit_code, attention, waiting, error, stderr }: WaitRow, target: JsonValue | undefined): WaitRow {
  return { sid, activity, duration_sec, process_exit_code, target, attention, waiting, error, stderr, result: "", status: statusOf(activity, "", textOf(error)) };
}
