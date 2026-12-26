/** What an agent has come to: from its `RESULT:` line, or from a field of the JSON that it prints. */

import { describeError } from "../os/errors.ts";
import { JsonError, isJsonList, isJsonObject, isTruthy, parsePythonJson, pythonStr, writeJson } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { pythonRepr, resultOf, strip, stripEnd } from "../os/text.ts";
import type { Entry } from "./frozen.ts";
import type { Logs } from "./logs.ts";
import { isKind } from "./session.ts";

const JSON_FIELD = "json-field:";
const STOPPED = "FAIL stopped";
const NO_EXTRACT = "FAIL extract";

/** Where the conclusion of a command is, as its config says. */
export type Extract = { readonly kind: "last-line" } | { readonly kind: "json-field"; readonly path: string };

export function extractOf(value: JsonValue | undefined): Extract | null {
  if (value === "last-line") return { kind: "last-line" };
  if (typeof value !== "string" || !value.startsWith(JSON_FIELD)) return null;
  const path = strip(value.slice(JSON_FIELD.length));
  return path === "" ? null : { kind: "json-field", path };
}

/** The values of a field in an output that is JSON, or that has JSON lines, one below the other. */
export function jsonFieldWords(text: string, path: string): string {
  const values = jsonFieldValues(text, path).map((value) => stripEnd(value)).filter(Boolean);
  // A closing line may repeat the text before it, which may have been cut off.
  const isRepeated = values.length > 1 && values.at(-1)?.startsWith(values.at(-2) ?? "");
  return (isRepeated ? values.toSpliced(-2, 1) : values).join("\n");
}

function jsonFieldValues(text: string, path: string): string[] {
  const whole = strip(text);
  // Not splitLines(): a JSON text may hold U+2028 as it is.
  const texts = parsed(whole) === undefined ? whole.split(/[\r\n]+/) : [whole];
  return texts.map((line) => fieldText(parsed(strip(line)), path)).filter((found) => found !== null);
}

function parsed(text: string): JsonValue | undefined {
  try {
    return parsePythonJson(text);
  } catch (error) {
    if (error instanceof JsonError) return undefined; // Agents print other lines, too.
    throw error;
  }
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
  let text: string;
  try {
    text = await logs.read(sid);
  } catch (error) {
    say(`cannot read the log of ${pythonRepr(sid)}: ${describeError(error)}`);
    return stored;
  }
  const found = resultOf(text) ?? (typeof stored === "string" ? resultOf(stored) : null);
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
