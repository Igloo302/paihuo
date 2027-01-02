/** Several sessions in few words: a status for each, how many there are of each, and one text. */

import { isJsonObject } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { textOf } from "../os/loose.ts";
import { conclusionLine, countCharacters, firstCharacters, oneLine } from "../os/text.ts";
import { isWaitOver } from "./session.ts";
import { ATTENTION, normalizeMessage } from "./waiting-approval.ts";

/** Characters of the text, and of what it says of one session. */
const SUMMARY_MAX = 4000;
const NOTE_MAX = 200;
/** In the order in which they are told. Only tasks of a batch can be `timed_out`. */
const STATUSES = ["ok", "failed", "timed_out", "running", "queued"] as const;

/** What a session does whose turn is over. */
const OVER: readonly (JsonValue | undefined)[] = ["waiting_for_input", "done", "failed"];
/** Only in the row of a session. A wait for this one alone is refused. */
export const MISSING = "missing";

type Status = (typeof STATUSES)[number];
export type Counts = { readonly [name in "total" | Status]: number };
/** What a wait tells of one session. A field that is undefined is not there. */
export type WaitRow = { readonly [name: string]: JsonValue | undefined };

/** All else, also what this version does not know, means that the turn goes on. */
export function isTurnOver(activity: JsonValue | undefined): boolean {
  return OVER.includes(activity);
}

/** The conclusion of a session for its row. */
export function conclusionIn(result: JsonValue | undefined): string {
  return conclusionLine(textOf(result));
}

/** `result` has to be a line from conclusionIn(). */
export function statusOf(activity: JsonValue, result: string, error: string): Status {
  if (activity === "queued") return "queued";
  if (error !== "" || activity === "failed" || activity === MISSING) return "failed";
  if (activity !== "done" && activity !== "waiting_for_input") return "running";
  return /^FAIL(?:$|[ :])/.test(result) ? "failed" : "ok";
}

/** Whether nobody has to wait for this session any more. */
export function isRowOver({ activity, attention }: WaitRow, onAttention = false): boolean {
  return isWaitOver(activity, attention, onAttention) || activity === MISSING;
}

/** Section 9.1: a wait that returns for `attention` still has `timed_out` while the turn runs. */
export function turnsStillRunning(rows: readonly WaitRow[]): boolean {
  return rows.some(({ activity }) => !isTurnOver(activity) && activity !== MISSING);
}

export function countsOf(rows: readonly WaitRow[]): Counts {
  const none = { total: rows.length, ok: 0, failed: 0, timed_out: 0, running: 0, queued: 0 };
  const count = (status: Status): number => rows.filter((row) => row["status"] === status).length;
  return { ...none, ...Object.fromEntries(STATUSES.map((status) => [status, count(status)])) };
}

/** How many went well, a line for each session as long as there is room, and one about the others. */
export function summaryOf(rows: readonly WaitRow[]): string {
  const counts = countsOf(rows);
  const others = STATUSES.slice(1).filter((status) => counts[status] > 0).map((status) => `${counts[status]} ${status}`);
  const lines = [[`${counts.ok}/${counts.total} ok`, ...others].join(", ")];
  let used = countCharacters(lines.join("\n"));
  for (const [index, row] of rows.entries()) {
    const line = lineOf(row);
    used += 1 + countCharacters(line);
    const left = rows.length - index - 1;
    // If this line takes the last place, the next one would find none for the words about the others.
    if (used + (left > 0 ? 1 + othersLine(left).length : 0) > SUMMARY_MAX) return [...lines, othersLine(left + 1)].join("\n");
    lines.push(line);
  }
  return lines.join("\n");
}

function othersLine(count: number): string {
  return `... (${count} more ${count === 1 ? "branch" : "branches"}; see sessions)`;
}

function lineOf(row: WaitRow): string {
  const [id = "", sid = "", target = "", status = ""] = [row["id"], row["sid"], row["target"], row["status"]].map(textOf);
  const name = id !== "" ? `${id} (${target})` : target === "" ? sid : `${target} (${sid})`; // In a batch it has an id.
  return `- [${status}] ${name}: ${firstCharacters(noteOf(row, status), NOTE_MAX)}`;
}

/** The conclusion, or what else there is to say. */
function noteOf(row: WaitRow, status: string): string {
  const [result, error, attention] = [row["result"], row["error"], row["attention"]].map((value) => oneLine(textOf(value)));
  if (result || error) return result || error || "";
  if (attention === ATTENTION) {
    const waiting = row["waiting"];
    const message = isJsonObject(waiting) ? normalizeMessage(waiting.get("message")) : null;
    if (message) return `approval-required: ${message}`;
  }
  if (attention) return `attention: ${attention}`;
  return status === "ok" ? "(no RESULT: line; use show for full output)" : status;
}
