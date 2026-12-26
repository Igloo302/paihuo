/** What a session has said, in answers that never fill the context of the one who asks. */

import { isJsonList, writeJson } from "../os/json.ts";
import { countCharacters, firstCharacters, lastCharacters, resultOf, splitLines } from "../os/text.ts";
import type { Answer } from "./answer.ts";
import { extractOf, jsonFieldWords } from "./conclusion.ts";
import type { Entry } from "./frozen.ts";
import type { Logs } from "./logs.ts";
import { detailsOf, isKind, stateOf } from "./session.ts";

/** Characters of `stdout`. */
const ANSWER_MAX = 6000;
const LIMIT = 20;

export interface ShowQuestion {
  readonly sid: string;
  /** How many of the newest lines; null for the usual number. Infinity is fine for both. */
  readonly limit: number | null;
  /** How many of them to leave out. */
  readonly offset: number;
  /** "result" for the conclusion only, "" for the output; anything else is refused. */
  readonly extract: string;
}

type Item = { readonly text: string };
type Shown = { readonly sid: string; readonly markdown: string; readonly items: readonly Item[] } & {
  readonly [name: string]: string | boolean | readonly Item[] | readonly string[];
};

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
  const items = lines.slice(Math.max(end - count, 0), end).map((text) => ({ text }));
  const files = filesOf(entry);
  const stdout = fitted({ sid, markdown, items, ...(files.length > 0 ? { files } : {}) });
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

/**
 * The JSON of it with at most 6000 characters, keeping the newest items. To cut the JSON itself
 * would leave the caller with something that cannot be parsed.
 */
function fitted(data: Shown): string {
  const whole = ifItFits(data);
  if (whole !== null) return whole;
  const { sid, items, markdown } = data;
  const bare: Shown = markdown === "" ? data : { ...data, markdown: "", markdown_truncated: true };
  // Nobody has asked for items, so the end of the text may take the place.
  const ends = halves(markdown !== "" && items.length === 0);
  const ended = firstThatFits(ends, (size) => ({ ...bare, markdown: lastCharacters(markdown, size) }));
  if (ended !== null) return ended;
  const text = ifItFits(bare);
  if (text !== null) return text;
  const cut: Shown = { ...bare, items: [], truncated: true };
  const kept = newest(items, ANSWER_MAX - countCharacters(writeJson(cut)));
  const last = kept.length === 0 ? items.at(-1) : undefined;
  const short = firstThatFits(halves(last !== undefined), (size) => ({
    ...cut,
    items: [{ text: firstCharacters(last?.text ?? "", size) }],
  }));
  return short ?? ifItFits({ ...cut, items: kept }) ?? writeJson({ sid, items: [], truncated: true });
}

/** 6000, 3000, 1500 ... 1. */
function halves(isWanted: boolean): number[] {
  const count = isWanted ? Math.floor(Math.log2(ANSWER_MAX)) + 1 : 0;
  return Array.from({ length: count }, (_, index) => Math.floor(ANSWER_MAX / 2 ** index));
}

function firstThatFits(sizes: readonly number[], data: (size: number) => Shown): string | null {
  for (const size of sizes) {
    const text = ifItFits(data(size));
    if (text !== null) return text;
  }
  return null;
}

function ifItFits(data: Shown): string | null {
  // A character has one or two units. To write down millions only to count them would take long.
  if (data.markdown.length > 2 * ANSWER_MAX || data.items.length > ANSWER_MAX) return null;
  const text = writeJson(data);
  return countCharacters(text) <= ANSWER_MAX ? text : null;
}

/** As many of the last items as have a place in so many characters. */
function newest(items: readonly Item[], room: number): readonly Item[] {
  let left = room;
  let from = items.length;
  for (; from > 0; from -= 1) {
    left -= countCharacters(writeJson({ text: items[from - 1]?.text })) + 2; // ", "
    if (left < 0) break;
  }
  return items.slice(from);
}
