/** GET /history and GET /stats handlers (kept out of core.ts for size limits). */

import type { JsonValue } from "../os/json.ts";
import type { Answer } from "./answer.ts";
import type { Opened } from "./core-parts.ts";
import type { Logs } from "./logs.ts";
import { historyAnswer, historyQuestion, statsAnswer, statsQuestion } from "./history-stats.ts";
import { onceSaved } from "./until-over.ts";

export async function observabilityHistory(
  opened: Opened,
  logs: Logs,
  fields: (name: string) => JsonValue | undefined,
  paramPresent: (name: string) => boolean,
): Promise<Answer> {
  const question = historyQuestion(fields, paramPresent);
  if ("status" in question) return question;
  return onceSaved(opened.store, historyAnswer(opened.store, logs, question));
}

export async function observabilityStats(
  opened: Opened,
  logs: Logs,
  fields: (name: string) => JsonValue | undefined,
  paramPresent: (name: string) => boolean,
): Promise<Answer> {
  const question = statsQuestion(fields, paramPresent);
  if ("status" in question) return question;
  return onceSaved(opened.store, statsAnswer(opened.store, logs, question));
}