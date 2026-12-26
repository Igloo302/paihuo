/**
 * registry.json: all sessions and runs, in the format of the Python version.
 *
 * Both versions read what the other one has written, so the way back is always open. Python starts
 * empty if it cannot read the file, and writes over it with the next task. Here such a file is
 * moved aside, for somebody may be able to repair it.
 */

import { constants } from "node:fs";
import { copyFile, lstat, rename } from "node:fs/promises";
import { basename } from "node:path";

import { utcStamp } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { StartError, unlessGone } from "../os/errors.ts";
import { makePrivate, readStart } from "../os/files.ts";
import { JsonError, isJsonObject, parsePythonJson, writeJson } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { strictText, strip } from "../os/text.ts";
import { frozen } from "./frozen.ts";

/** Of the file, in bytes. A text of JavaScript cannot be much longer. */
const SIZE_MAX = 500_000_000;

export interface Registry {
  /** The sessions of each run, in the order of their start. */
  readonly runs: ReadonlyMap<string, JsonValue>;
  /** An entry that is no object is no session, but it stays in the file. */
  readonly sessions: ReadonlyMap<string, JsonValue>;
}

/**
 * What is in the file; nothing if there is none, or none that can be read.
 *
 * An error of the system comes through: the file may be all right, and it must not be written over.
 */
export async function readRegistry(path: string, clock: Clock, say: (line: string) => void): Promise<Registry> {
  const start = await readStart(path, SIZE_MAX);
  if (start === null) {
    // The next write would put a file in the place of a link, and then no session would come back.
    const isLink = (await unlessGone(lstat(path))) !== undefined;
    if (isLink) throw new StartError(`${basename(path)} is a link to a file that is not there`);
    return { runs: new Map(), sessions: new Map() };
  }
  if (start.cut) throw new Error(`${basename(path)} is larger than ${SIZE_MAX} bytes`);
  const stamp = utcStamp(clock.date()).replace(/[-:]/g, "");
  try {
    const all = objectIn(start.bytes);
    const sessions = part(all, "sessions");
    if (isJsonObject(all.get("runs") ?? new Map())) return { runs: part(all, "runs"), sessions };
    const place = await setAside(path, stamp, (next) => copyFile(path, next, constants.COPYFILE_EXCL));
    say(`${basename(path)}: "runs" is not an object; a copy of the file is ${place}, and paihuo starts without runs`);
    return { runs: new Map(), sessions };
  } catch (error) {
    if (!(error instanceof JsonError)) throw error;
    const place = await setAside(path, stamp, (next) => rename(path, next));
    const what = `${basename(path)} cannot be read (${error.message})`;
    say(`${what}: it is now ${place}, and paihuo starts without sessions; stop paihuo before you put it back`);
    return { runs: new Map(), sessions: new Map() };
  }
}

function objectIn(bytes: Uint8Array): JsonObject {
  const text = strictText(bytes);
  if (text === null) throw new JsonError("not UTF-8");
  // Python creates the file before it writes it for the first time.
  const all = strip(text) === "" ? new Map() : parsePythonJson(text);
  if (!isJsonObject(all)) throw new JsonError("not an object");
  return all;
}

function part(all: JsonObject, name: string): JsonObject {
  const found = all.get(name) ?? new Map<string, JsonValue>();
  if (!isJsonObject(found)) throw new JsonError(`"${name}" is not an object`);
  return new Map([...found].map(([key, value]) => [key, frozen(value)]));
}

/** Keeps the file under a name that nobody has, and returns that. */
async function setAside(path: string, stamp: string, keep: (place: string) => Promise<void>): Promise<string> {
  for (let number = 1; ; number += 1) {
    const place = `${path}.unreadable-${stamp}${number === 1 ? "" : `-${number}`}`;
    if ((await unlessGone(lstat(place))) !== undefined) continue;
    await keep(place);
    // It has the words of all tasks. If the rights cannot be changed, they are as they were.
    await makePrivate(place).catch(() => undefined);
    return basename(place);
  }
}

/** The whole file, byte for byte as Python writes it. All values have to be frozen. */
export function registryText({ runs, sessions }: Registry): string {
  return `{\n  "runs": ${partText(runs)},\n  "sessions": ${partText(sessions)}\n}\n`;
}

function partText(part: ReadonlyMap<string, JsonValue>): string {
  if (part.size === 0) return "{}";
  const items = [...part].map(([key, value]) => `    ${writeJson(key)}: ${valueText(value)}`);
  return `{\n${items.join(",\n")}\n  }`;
}

// Each write is one of all sessions, and most of them have not changed since the last one.
const texts = new WeakMap<object, string>();

function valueText(value: JsonValue): string {
  if (typeof value !== "object" || value === null) return writeJson(value);
  const known = texts.get(value);
  if (known !== undefined) return known;
  // No line end within a text is a real one in JSON.
  const text = writeJson(value, 2).replaceAll("\n", "\n    ");
  texts.set(value, text);
  return text;
}
