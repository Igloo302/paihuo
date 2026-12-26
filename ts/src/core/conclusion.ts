/** What an agent has come to: from its `RESULT:` line, or from a field of the JSON that it prints. */

import { Pieces } from "../os/clock.ts";
import { describeError } from "../os/errors.ts";
import { isJsonList, isJsonObject, isTruthy, pythonJsonIn, pythonStr, writeJson } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { countCharacters, firstCharacters, lastLine, pythonRepr, resultOf, strip, stripEnd } from "../os/text.ts";
import type { Entry } from "./frozen.ts";
import type { Logs } from "./logs.ts";
import { isKind } from "./session.ts";

const JSON_FIELD = "json-field:";
/** The conclusion of a turn that somebody has stopped, and of one that a command has ended without any. */
export const STOPPED = "FAIL stopped";
export const NO_EXTRACT = "FAIL extract";

/** Where the conclusion of a command is, as its config says. */
export type Extract = { readonly kind: "last-line" } | { readonly kind: "json-field"; readonly path: string };

export function extractOf(value: JsonValue | undefined): Extract | null {
  if (value === "last-line") return { kind: "last-line" };
  if (typeof value !== "string" || !value.startsWith(JSON_FIELD)) return null;
  const path = strip(value.slice(JSON_FIELD.length));
  return path === "" ? null : { kind: "json-field", path };
}

/** The values of a field in an output that is JSON, or that has JSON lines, one below the other. */
export async function jsonFieldWords(text: string, path: string): Promise<string> {
  const words: string[] = [];
  for await (const value of jsonFieldValues(text, path)) words.push(stripEnd(value));
  return joinedWords(words.filter(Boolean));
}

/** The first characters of the same, without a look at the rest of a long output. */
export async function firstFieldWords(text: string, path: string, count: number): Promise<string> {
  const words: string[] = [];
  let sure = 0;
  for await (const value of jsonFieldValues(text, path)) {
    const word = stripEnd(value);
    if (word === "") continue;
    words.push(word);
    // Only the last two may be one and the same.
    if (words.length > 2) sure += countCharacters(words.at(-3) ?? "") + 1;
    if (sure >= count) break;
  }
  return firstCharacters(sure >= count ? words.join("\n") : joinedWords(words), count);
}

/** One below the other. A closing line may repeat the text before it, which may have been cut off. */
function joinedWords(values: readonly string[]): string {
  const isRepeated = values.length > 1 && values.at(-1)?.startsWith(values.at(-2) ?? "");
  return (isRepeated ? values.toSpliced(-2, 1) : values).join("\n");
}

/** Each line is read only when somebody asks for its value. There may be millions, so others get their turn in between. */
export async function* jsonFieldValues(text: string, path: string, newestFirst = false): AsyncGenerator<string, void> {
  const whole = strip(text);
  const only = fieldsIn(whole);
  if (only !== undefined) {
    const found = fieldText(only, path);
    if (found !== null) yield found;
    return;
  }
  const pieces = new Pieces();
  for (const line of newestFirst ? linesFromEnd(whole) : linesFromStart(whole)) {
    const found = fieldText(fieldsIn(strip(line)), path);
    if (found !== null) yield found;
    if (pieces.isLong) await pieces.pause();
  }
}

/** One at a time: only to make a list of millions would take long. Not splitLines(): a JSON text may hold U+2028 as it is. */
function* linesFromStart(text: string): Generator<string, void> {
  for (let start = 0; start < text.length; ) {
    let end = start;
    while (end < text.length && !isLineEnd(text, end)) end += 1;
    if (end > start) yield text.slice(start, end);
    start = end + 1;
  }
}

function* linesFromEnd(text: string): Generator<string, void> {
  for (let end = text.length; end > 0; ) {
    let start = end;
    while (start > 0 && !isLineEnd(text, start - 1)) start -= 1;
    if (end > start) yield text.slice(start, end);
    end = start - 1;
  }
}

function isLineEnd(text: string, at: number): boolean {
  const code = text.charCodeAt(at);
  return code === 0x0a || code === 0x0d;
}

/** What a command has come to, as its config says; null if it has not said it. */
export async function commandConclusion(text: string, extract: Extract): Promise<string | null> {
  if (extract.kind === "last-line") return lastLine(text);
  // The last line that has the field: usage, for example, may come after it.
  return strip(await newestValue(text, extract.path)) || null;
}

/** The last value of a field; "" if there is none. */
export async function newestValue(text: string, path: string): Promise<string> {
  return (await jsonFieldValues(text, path, true).next()).value ?? "";
}

/** The object or list in a line; nothing else has fields. Most other lines are told by their ends, without a look at the rest. */
function fieldsIn(line: string): JsonValue | undefined {
  const isObject = line.startsWith("{") && line.endsWith("}");
  return isObject || (line.startsWith("[") && line.endsWith("]")) ? pythonJsonIn(line) : undefined;
}

/** The value at a path such as `out.0.text`, as a text. Null if there is none. */
function fieldText(value: JsonValue | undefined, path: string): string | null {
  let found = value;
  for (const part of path.split(".")) {
    if (isJsonObject(found)) found = found.get(part);
    else if (isJsonList(found) && /^[0-9]+$/.test(part)) found = found[Number(part)];
    else return null;
  }
  if (found === undefined || found === null) return null;
  return typeof found === "object" && (isJsonObject(found) || isJsonList(found)) ? writeJson(found) : pythonStr(found);
}

/**
 * The final result of a session that is over; null if it gave none.
 *
 * It is settled once, when the turn ends. So a list of sessions does not have to read every log,
 * and what a command has left behind cannot change it later.
 */
export async function conclusionOf(
  sid: string,
  entry: Entry,
  logs: Logs,
  say: (line: string) => void,
): Promise<JsonValue> {
  const stored = entry.get("result") ?? null;
  if (isTruthy(entry.get("settled")) || !logCounts(entry)) return stored;
  try {
    return conclusionFrom(entry, await logs.read(sid));
  } catch (error) {
    say(`cannot read the log of ${pythonRepr(sid)}: ${describeError(error)}`);
    return stored;
  }
}

/** The same for a log that somebody has read already. */
export function conclusionFrom(entry: Entry, log: string): JsonValue {
  const stored = entry.get("result") ?? null;
  if (!logCounts(entry)) return stored;
  const found = resultOf(log) ?? (typeof stored === "string" ? resultOf(stored) : null);
  return found ?? (isTruthy(stored) ? stored : null);
}

/** Whether a RESULT: line in the log counts more than the stored result. */
function logCounts(entry: Entry): boolean {
  const result = entry.get("result");
  const stored = isTruthy(result) ? pythonStr(result ?? null) : "";
  if (!stored.startsWith("FAIL")) return true;
  // An agent that is asked to stop may still give a RESULT: line.
  if (!isKind(entry, "cli")) return stored === STOPPED;
  // A command may well succeed and still end with a line like "FAIL: 0".
  return stored === NO_EXTRACT || (entry.get("activity") !== "failed" && stored !== STOPPED);
}
