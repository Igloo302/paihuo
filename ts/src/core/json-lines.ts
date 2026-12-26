/**
 * What the files of all programs have in common: one JSON object on each line.
 *
 * Nobody has described these formats, and they change. So what is taken is named, and all else
 * stays behind: these files also know accounts, costs and settings. If something that is not known
 * may have words of the conversation in it, somebody has to hear of it.
 */

import { createdSeconds, utcStamp } from "../os/clock.ts";
import { JsonError, isJsonList, isJsonObject, parseJson } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import type { Line, LinesFile } from "../os/lines.ts";
import { strictText, strip } from "../os/text.ts";
import type { Gaps } from "./gaps.ts";

/** Of one file, in bytes. Of a larger one the end counts. */
const FILE_MAX = 200_000_000;
/** The names under which programs keep words. */
const WORD_FIELDS: readonly string[] = ["content", "input", "lines", "message", "output", "parts", "prompt", "text"];
/** Two words, or characters of other languages: they need no space between them. */
const LIKE_WORDS = /\s|[^\0-\x7f]/;
/** What stands next to the words in a block, and is none. */
const NEXT_TO_WORDS: readonly string[] = ["cache_control", "id", "signature", "type"];

/** Where the part of a file begins that is read. */
export function beginOf(size: number, gaps: Gaps): number {
  if (size <= FILE_MAX) return 0;
  gaps.note("only the last 200 MB of its file were read");
  return size - FILE_MAX;
}

export interface JsonLine {
  /** Where it begins in the file. */
  readonly at: number;
  /** Null if it cannot be read. That is in the gaps already. */
  readonly fields: JsonObject | null;
}

/** The objects in a part of a file, one on each line that somebody wants. */
export async function* objectsIn(
  file: LinesFile,
  gaps: Gaps,
  start: number,
  end = file.size,
  isWanted = (_at: number): boolean => true,
): AsyncGenerator<JsonLine> {
  for await (const line of file.lines(start, end)) {
    const fields = isWanted(line.at) ? fieldsOf(line, gaps) : undefined;
    if (fields !== undefined) yield { at: line.at, fields };
  }
}

/** Undefined for an empty line. */
function fieldsOf({ bytes, isWhole }: Line, gaps: Gaps): JsonObject | null | undefined {
  if (bytes === null) {
    gaps.count("long");
    return null;
  }
  const text = strictText(bytes);
  if (text !== null && strip(text) === "") return undefined;
  const found = text === null ? null : parsed(text);
  if (isJsonObject(found ?? undefined)) return found as JsonObject;
  if (isWhole) gaps.count("unreadable");
  else gaps.note("its last line is still being written");
  return null;
}

function parsed(text: string): JsonValue {
  try {
    return parseJson(text);
  } catch (error) {
    if (error instanceof JsonError) return null;
    throw error;
  }
}

/** The text in a field; null if there is none, or something else. */
export function textIn(fields: JsonObject | null, name: string): string | null {
  const value = fields?.get(name);
  return typeof value === "string" ? value : null;
}

export function objectIn(fields: JsonObject | null, name: string): JsonObject | null {
  const value = fields?.get(name);
  return isJsonObject(value) ? value : null;
}

/** The objects in a list; none if it is no list. */
export function objectsOf(value: JsonValue | undefined): readonly JsonObject[] {
  return isJsonList(value) ? value.filter(isJsonObject) : [];
}

/**
 * The blocks of a message; a text alone is one block. What has another form is counted as `kind`,
 * if there are words in it.
 */
export function blocksOf(content: JsonValue | undefined, kind: string, gaps: Gaps): readonly JsonObject[] {
  if (typeof content === "string") return [new Map([["type", "text"], ["text", content]])];
  const others = isJsonList(content) ? content.filter((item) => !isJsonObject(item)) : content;
  if (mayHaveWords(others, true)) gaps.unknown(kind);
  return objectsOf(content);
}

/** The words of a block, which stand in the field `name`. Those that stand elsewhere are counted. */
export function wordsOf(block: JsonObject, name: string, kind: string, gaps: Gaps): string {
  const words = block.get(name);
  if (typeof words === "string") return words;
  const others = [...block].filter(([other]) => !NEXT_TO_WORDS.includes(other)).map(([, value]) => value);
  if (mayHaveWords(others, true)) gaps.unknown(kind);
  return "";
}

/** When a line was written, in whole seconds. */
export function stampIn(fields: JsonObject): string | null {
  const seconds = createdSeconds(textIn(fields, "timestamp") ?? undefined);
  return seconds === null ? null : utcStamp(seconds * 1000);
}

/** Whether something that nobody knows may be a part of the conversation. */
export function mayHaveWords(value: JsonValue | undefined, isNamed = false): boolean {
  if (typeof value === "string") return value !== "" && (isNamed || LIKE_WORDS.test(value));
  if (isJsonList(value)) return value.some((item) => mayHaveWords(item, isNamed));
  return isJsonObject(value) && [...value].some(([name, item]) => mayHaveWords(item, isNamed || WORD_FIELDS.includes(name)));
}
