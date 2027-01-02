/** Row shapes for a batch task. */

import type { JsonValue } from "../os/json.ts";
import { textOf } from "../os/loose.ts";
import { firstCharacters, oneLine } from "../os/text.ts";
import { WORDS_MAX } from "./answer.ts";
import type { Answer } from "./answer.ts";
import type { StartQuestion } from "./tasks.ts";

export interface BatchTask {
  readonly id: string;
  readonly task: Omit<StartQuestion, "run">;
  readonly limit: number | null;
}
import { conclusionIn } from "./summary.ts";
import type { WaitRow } from "./summary.ts";

/** The fields of a row in their order. Those that are undefined are not there. */
export function rowOf({ id, task: { target } }: BatchTask, { sid = null, activity, status, ...more }: WaitRow): WaitRow {
  const { result = "", duration_sec = null, process_exit_code = null, attention, waiting, error, stderr, ignored } = more;
  return { id, sid, target, activity, status, result, duration_sec, process_exit_code, attention, waiting, error, stderr, ignored };
}

export function failedRow(task: BatchTask, reason: string, stderr?: Answer["body"][string]): WaitRow {
  return rowOf(task, failure(reason, stderr));
}

export function failure(reason: Answer["body"][string], stderr?: Answer["body"][string]): WaitRow {
  const error = oneLine(wordsOf(reason)) || "failed";
  const more = firstCharacters(wordsOf(stderr), WORDS_MAX) || undefined;
  const line = error.startsWith("FAIL ") ? error : `FAIL ${error}`;
  return { activity: "failed", status: "failed", result: conclusionIn(line), error, stderr: more };
}

/** Why a task has no session. Vibe Island may have failed, and that is a 200 as well. */
export function reasonOf({ status, body: { error, stderr, stdout } }: Answer): string {
  const words = status === 200 ? [stderr, stdout, error, "start failed"] : [error, stderr, `start failed (HTTP ${status})`];
  return words.map(wordsOf).find((word) => word !== "") ?? "";
}

export function wordsOf(value: Answer["body"][string]): string {
  return textOf(value as JsonValue | undefined);
}