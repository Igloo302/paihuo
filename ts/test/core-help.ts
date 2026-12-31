/** What the tests of core/ need: its vectors, and an installation with a past. */

import { mkdirSync, readFileSync, utimesSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import type { TestContext } from "node:test";

import { HandClock } from "../src/os/clock.ts";
import { parseJson } from "../src/os/json.ts";
import type { JsonObject, JsonValue } from "../src/os/json.ts";
import { folder, joined } from "./help.ts";
import type { Digest, Parts } from "./help.ts";

type Call = readonly [string, { readonly [name: string]: string | number }?];

export interface FolderVector {
  readonly name: string;
  readonly registry: string;
  readonly logs: Readonly<Record<string, Parts>>;
  readonly said: string;
  readonly settled: string;
  readonly answers: readonly { readonly call: Call; readonly status: number; readonly body: string | Digest }[];
  readonly after: string;
}

export interface CoreVectors {
  readonly home: string;
  readonly base: string;
  readonly now: number;
  readonly configs: readonly {
    readonly kind: "acp" | "cli" | "a2a";
    readonly text: string;
    readonly found: string;
    readonly said: string;
  }[];
  readonly words: readonly { readonly word: string; readonly acp: string; readonly cli: string }[];
  readonly urls: readonly { readonly url: string; readonly good: boolean }[];
  readonly fields: readonly { readonly text: string; readonly path: string; readonly words: string }[];
  readonly strs: readonly { readonly json: string; readonly str: string; readonly true: boolean }[];
  readonly begun: readonly { readonly at: unknown; readonly seconds: number | null }[];
  readonly runs: readonly { readonly runs: string; readonly sids: readonly string[] }[];
  readonly conclusions: readonly { readonly entry: string; readonly log: string | null; readonly conclusion: unknown }[];
  /** A number stands for so many more rows like the one before it. */
  readonly summaries: readonly {
    readonly rows: readonly (object | number)[];
    readonly counts: Readonly<Record<string, number>>;
    readonly text: string | Digest;
  }[];
  readonly statuses: readonly (readonly [unknown, string, string, string])[];
  readonly results: readonly { readonly json: string; readonly line: string }[];
  readonly ages: {
    readonly registry: string;
    readonly files: Readonly<Record<string, number>>;
    readonly keep_days: number;
    readonly now: number;
    readonly said: string;
    readonly left: readonly string[];
    readonly after: string;
  };
  readonly folders: readonly FolderVector[];
}

export const CORE_VECTORS_FILE = join(import.meta.dirname, "core_vectors.json");
export const coreVectors = JSON.parse(readFileSync(CORE_VECTORS_FILE, "utf8")) as CoreVectors;

/** The date at which the vectors were made. */
export const NOW_MS = Math.round(coreVectors.now * 1000);

/** A value as it comes out of registry.json. */
export function value(given: unknown): JsonValue {
  return parseJson(JSON.stringify(given));
}

export function entryOf(fields: object): JsonObject {
  return value(fields) as JsonObject;
}

export interface Installation {
  readonly folder: string;
  readonly registry: string;
  readonly clock: HandClock;
  /** What was said on stderr so far. */
  readonly said: string[];
  readonly say: (line: string) => void;
  log(name: string): string;
  readRegistry(): string;
}

/** A folder with these sessions. A log is named with its ending; `ages` are in days. */
export function installation(
  t: TestContext,
  registry: string | object | null,
  logs: Readonly<Record<string, string>> = {},
  ages: Readonly<Record<string, number>> = {},
): Installation {
  const place = folder(t);
  const path = join(place, "registry.json");
  const log = (name: string): string => `${place}/logs/${name}`;
  mkdirSync(join(place, "logs"), { mode: 0o700 });
  if (registry !== null) writeFileSync(path, typeof registry === "string" ? registry : JSON.stringify(registry));
  for (const [name, text] of Object.entries(logs)) {
    mkdirSync(dirname(log(name)), { recursive: true });
    writeFileSync(log(name), text);
    const at = coreVectors.now - (ages[name] ?? 0) * 86_400;
    utimesSync(log(name), at, at);
  }
  const said: string[] = [];
  return {
    folder: place,
    registry: path,
    clock: new HandClock(NOW_MS),
    said,
    say: (line) => void said.push(line),
    log,
    readRegistry: () => readFileSync(path, "utf8"),
  };
}

/** The logs of a vector, by the names of their files. */
export function logFiles(logs: Readonly<Record<string, Parts>>): Record<string, string> {
  return Object.fromEntries(Object.entries(logs).map(([sid, parts]) => [`${sid}.md`, joined(parts)]));
}
