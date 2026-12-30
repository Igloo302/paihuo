/** What a session has said, in answers that never fill the context of the one who asks. */

import { isJsonList } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { resultOf, splitLines } from "../os/text.ts";
import type { Answer } from "./answer.ts";
import { extractOf, jsonFieldWords } from "./conclusion.ts";
import { ANSWER_MAX, fitted } from "./fitted.ts";
import type { Entry } from "./frozen.ts";
import type { Logs } from "./logs.ts";
import { detailsOf, isKind, stateOf } from "./session.ts";

const LIMIT = 20;

export interface ShowQuestion {
  readonly sid: string;
  /** How many of the newest lines; null for the usual number. Infinity is fine for both. */
  readonly limit: number | null;
  /** How many of them to leave out. */
  readonly offset: number;
  /** "result" for the conclusion only, "" for the output; anything else is refused. */
  readonly extract: string;
  /** Whether MCP asks. As in paihuo.py, a wrong `extract` is named there before an unknown sid, unless that is on a node. */
  readonly isTool?: boolean;
}

/** The output of the latest turn. `offset` is how many of the newest lines to leave out. */
export async function showAnswer(
  sid: string,
  entry: Entry,
  logs: Logs,
  isRunning: boolean,
  limit: number | null,
  offset: number,
): Promise<Answer> {
  const markdown = await shownText(entry, await logs.read(sid), isRunning);
  const lines = splitLines(markdown);
  const end = Math.max(lines.length - offset, 0);
  const count = Math.min(limit ?? LIMIT, ANSWER_MAX); // More never fit, and a log may have millions.
  const items = lines.slice(Math.max(end - count, 0), end).map((text) => new Map([["text", text]]));
  const files = filesOf(entry);
  const page = { sid, markdown, items, ...(files.length > 0 ? { files } : {}) };
  const stdout = fitted(new Map<string, JsonValue>(Object.entries(page)));
  return { status: 200, body: { exit_code: 0, stdout, stderr: "", ...detailsOf(entry) } };
}

/** The log, or the words in it: an agent that can go on may write JSON, which nobody wants to read. */
export async function shownText(entry: Entry, log: string, isRunning: boolean): Promise<string> {
  const extract = extractOf(entry.get("extract"));
  if (!entry.has("session") || extract?.kind !== "json-field") return log;
  return (await jsonFieldWords(log, extract.path)) || (isRunning ? "" : log);
}

/** Only the conclusion. While a turn runs, it is what the agent has said so far. */
export async function conclusionAnswer(sid: string, entry: Entry, logs: Logs, isRunning: boolean): Promise<Answer> {
  const { activity, result } = stateOf(entry);
  const isOver = activity !== "processing";
  // The last line of a command that still runs may be half written.
  const isHalf = isRunning && isKind(entry, "cli");
  const found = isOver || isHalf ? result : resultOf(await logs.read(sid));
  const files = isOver ? filesOf(entry) : [];
  const body = { exit_code: 0, found: found !== null, result: found ?? "", stderr: "", ...detailsOf(entry) };
  return { status: 200, body: files.length > 0 ? { ...body, files } : body };
}

/** The files that the agent has handed back. */
export function filesOf(entry: Entry): readonly string[] {
  const files = entry.get("files");
  return isJsonList(files) ? files.filter((path): path is string => typeof path === "string" && path !== "") : [];
}
