/** Dispatch history and compression stats from registry entries and log sizes. */

import { createdSeconds } from "../os/clock.ts";
import type { JsonValue, Writable } from "../os/json.ts";
import { textOf } from "../os/loose.ts";
import { countCharacters, strip } from "../os/text.ts";
import type { Answer, Body } from "./answer.ts";
import { refusal } from "./answer.ts";
import { conclusionOf } from "./conclusion.ts";
import type { Entry } from "./frozen.ts";
import type { Logs } from "./logs.ts";
import type { Store } from "./store.ts";

export const HISTORY_DEFAULT = 20;
export const HISTORY_MAX = 100;

const FAIL_RESULT = /^FAIL(?:$|[ :])/;
const LOCAL_PREFIXES = ["acp:", "cli:", "a2a:", "grokbot:", "gemini:", "doubao:"] as const;
const LOCAL_KINDS = ["cli", "acp", "a2a", "grokbot", "gemini", "doubao"] as const;

type RangeQuestion = { readonly since?: string; readonly until?: string; readonly target?: string };
export type HistoryQuestion = RangeQuestion & { readonly limit: number };

type HistoryRowStatus = "ok" | "failed" | "running";

type HistoryRow = Writable & {
  readonly target: JsonValue;
  readonly status: HistoryRowStatus;
  readonly activity: JsonValue;
  readonly duration_sec: JsonValue;
  readonly exit_code: JsonValue;
  readonly raw_output_chars: number;
  readonly conclusion_chars: number;
  readonly sid: string;
  readonly run?: string;
  readonly at?: JsonValue;
};

/** Same rule as history_stats.status_of in Python (not wait-table statusOf). */
export function historyStatusOf(activity: JsonValue, result: JsonValue): HistoryRowStatus {
  if (activity === "failed") return "failed";
  if (
    activity === null ||
    activity === undefined ||
    activity === "" ||
    activity === "processing" ||
    activity === "queued"
  ) {
    return "running";
  }
  if (activity !== "done" && activity !== "waiting_for_input") return "running";
  return FAIL_RESULT.test(textOf(result)) ? "failed" : "ok";
}

/** Local dispatch row (parity with history_stats.is_dispatch_entry). */
export function isDispatchEntry(entry: Entry | undefined): boolean {
  if (entry === undefined) return false;
  if (strip(textOf(entry.get("node"))) !== "") return false;
  const target = entry.get("target");
  if (typeof target !== "string" || strip(target) === "") return false;
  const kind = entry.get("kind");
  if (typeof kind === "string" && (LOCAL_KINDS as readonly string[]).includes(kind)) return true;
  return LOCAL_PREFIXES.some((prefix) => target.startsWith(prefix));
}

function percentile(values: readonly number[], part: number): number | null {
  if (values.length === 0) return null;
  const ordered = [...values].sort((a, b) => a - b);
  if (ordered.length === 1) return ordered[0] ?? null;
  const rank = (ordered.length - 1) * (part / 100);
  const low = Math.floor(rank);
  const high = Math.ceil(rank);
  if (low === high) return ordered[low] ?? null;
  const weight = rank - low;
  return (ordered[low] ?? 0) + ((ordered[high] ?? 0) - (ordered[low] ?? 0)) * weight;
}

function parseStamp(value: string, name: string): { readonly sec: number | null; readonly error: string | null } {
  const trimmed = strip(value);
  if (trimmed === "") return { sec: null, error: null };
  const sec = createdSeconds(trimmed);
  if (sec === null) return { sec: null, error: `${name} must be an ISO 8601 UTC timestamp` };
  return { sec, error: null };
}

function parseLimit(raw: JsonValue | undefined): number | Answer {
  const text = strip(textOf(raw));
  if (text === "") return HISTORY_DEFAULT;
  if (!/^\d+$/.test(text)) return refusal(400, "limit must be an integer");
  const num = Number(text);
  if (num < 1) return refusal(400, "limit must be >= 1");
  return Math.min(num, HISTORY_MAX);
}

function rangeQuestion(
  fields: (name: string) => JsonValue | undefined,
  paramPresent: (name: string) => boolean,
): RangeQuestion | Answer {
  const since = strip(textOf(fields("since")));
  const until = strip(textOf(fields("until")));
  const sinceParsed = parseStamp(since, "since");
  if (sinceParsed.error !== null) return refusal(400, sinceParsed.error);
  const untilParsed = parseStamp(until, "until");
  if (untilParsed.error !== null) return refusal(400, untilParsed.error);
  if (sinceParsed.sec !== null && untilParsed.sec !== null && sinceParsed.sec > untilParsed.sec) {
    return refusal(400, "since must not be after until");
  }
  let target: string | undefined;
  if (paramPresent("target")) {
    const filtered = strip(textOf(fields("target")));
    if (filtered === "") return refusal(400, "target must be a non-empty string");
    target = filtered;
  }
  return {
    ...(since !== "" ? { since } : {}),
    ...(until !== "" ? { until } : {}),
    ...(target === undefined ? {} : { target }),
  };
}

export function historyQuestion(
  fields: (name: string) => JsonValue | undefined,
  paramPresent: (name: string) => boolean = () => false,
): HistoryQuestion | Answer {
  const limit = parseLimit(fields("limit"));
  if (typeof limit !== "number") return limit;
  const range = rangeQuestion(fields, paramPresent);
  if ("status" in range) return range;
  return { limit, ...range };
}

export function statsQuestion(
  fields: (name: string) => JsonValue | undefined,
  paramPresent: (name: string) => boolean = () => false,
): RangeQuestion | Answer {
  return rangeQuestion(fields, paramPresent);
}

async function conclusionChars(sid: string, entry: Entry, logs: Logs): Promise<number> {
  if (entry.get("activity") === "processing") return 0;
  const text = textOf(await conclusionOf(sid, entry, logs, () => undefined));
  return countCharacters(text);
}

async function collectRows(store: Store, logs: Logs, question: RangeQuestion): Promise<HistoryRow[]> {
  const sinceSec = question.since === undefined ? null : createdSeconds(question.since);
  const untilSec = question.until === undefined ? null : createdSeconds(question.until);
  const rows: { readonly at: number; readonly sid: string; readonly row: HistoryRow }[] = [];
  for (const sid of store.sids()) {
    const entry = store.get(sid);
    if (entry === undefined || !isDispatchEntry(entry)) continue;
    const target = textOf(entry?.get("target"));
    if (question.target !== undefined && target !== question.target) continue;
    const atSec = createdSeconds(entry?.get("at"));
    if (sinceSec !== null && (atSec === null || atSec < sinceSec)) continue;
    if (untilSec !== null && (atSec === null || atSec > untilSec)) continue;
    const activity = entry?.get("activity") ?? "done";
    const result = entry?.get("result");
    const run = entry?.get("run");
    const at = entry?.get("at");
    const row: HistoryRow = {
      target: entry?.get("target") ?? null,
      status: historyStatusOf(activity, result ?? ""),
      activity,
      duration_sec: entry?.get("duration_sec") ?? null,
      exit_code: entry?.get("process_exit_code") ?? null,
      raw_output_chars: await logs.characterCount(sid),
      conclusion_chars: await conclusionChars(sid, entry, logs),
      sid,
      ...(typeof run === "string" && strip(run) !== "" ? { run: run.trim() } : {}),
      ...(at !== undefined ? { at } : {}),
    };
    rows.push({ at: atSec ?? Number.NEGATIVE_INFINITY, sid, row });
  }
  rows.sort((left, right) => (left.at === right.at ? right.sid.localeCompare(left.sid) : right.at - left.at));
  return rows.map(({ row }) => row);
}

function aggregate(rows: readonly HistoryRow[]): Writable {
  let ok = 0;
  let failed = 0;
  const durations: number[] = [];
  let rawSum = 0;
  let conclusionSum = 0;
  for (const row of rows) {
    if (row.status === "ok") ok += 1;
    if (row.status === "failed") failed += 1;
    const duration = row.duration_sec;
    if (typeof duration === "number" && Number.isFinite(duration)) durations.push(duration);
    rawSum += row.raw_output_chars;
    conclusionSum += row.conclusion_chars;
  }
  const finished = ok + failed;
  return {
    count: rows.length,
    finished,
    ok,
    failed,
    success_rate: finished === 0 ? null : Math.round((ok / finished) * 10_000) / 10_000,
    raw_output_chars: rawSum,
    conclusion_chars: conclusionSum,
    compression_ratio: conclusionSum > 0 ? Math.round((rawSum / conclusionSum) * 1000) / 1000 : null,
    duration_sec: {
      min: durations.length === 0 ? null : Math.min(...durations),
      max: durations.length === 0 ? null : Math.max(...durations),
      mean: durations.length === 0 ? null : Math.round((durations.reduce((a, b) => a + b, 0) / durations.length) * 1000) / 1000,
      p50: percentile(durations, 50),
      p90: percentile(durations, 90),
    },
  };
}

function statsBody(rows: readonly HistoryRow[], question: RangeQuestion): Writable {
  const buckets = new Map<string, HistoryRow[]>();
  for (const row of rows) {
    const target = textOf(row.target);
    const list = buckets.get(target) ?? [];
    list.push(row);
    buckets.set(target, list);
  }
  const targets: Record<string, Writable> = {};
  for (const [target, bucket] of [...buckets.entries()].sort(([a], [b]) => a.localeCompare(b))) {
    targets[target] = aggregate(bucket);
  }
  const summary = aggregate(rows) as Record<string, Writable>;
  return {
    ...summary,
    targets,
    ...(question.since === undefined ? {} : { since: question.since }),
    ...(question.until === undefined ? {} : { until: question.until }),
    ...(question.target === undefined ? {} : { target: question.target }),
  };
}

export async function historyAnswer(store: Store, logs: Logs, question: HistoryQuestion): Promise<Answer> {
  const rows = await collectRows(store, logs, question);
  return { status: 200, body: { total: rows.length, history: rows.slice(0, question.limit) } };
}

export async function statsAnswer(store: Store, logs: Logs, question: RangeQuestion): Promise<Answer> {
  const rows = await collectRows(store, logs, question);
  return { status: 200, body: statsBody(rows, question) as Body };
}