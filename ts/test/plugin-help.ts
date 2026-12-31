/** What the tests of plugins need: their vectors, and plugins that do as a test says. */

import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";

import { speakerIn } from "./acp-help.ts";

/** What is JSON in them stays a text: JSON.parse() would change it. */
export interface PluginVectors {
  readonly limits: Readonly<Record<"ACP_TURN_HARD_SEC" | "FILES_CHARS_MAX" | "FILES_MAX" | "PLUGIN_API" | "TARGET_TIMEOUT_MAX_SEC", number>>;
  readonly words: Readonly<Record<"PLUGIN_ENV" | "PLUGIN_FIELDS" | "PLUGIN_OPTIONS" | "PLUGIN_RESERVED", readonly string[]>>;
  /** Each as plugins/echo/plugin.json. `elsewhere` is how many problems it has in a folder of any name. */
  readonly manifests: readonly {
    readonly text: string;
    readonly problems: readonly string[];
    readonly elsewhere: number;
    readonly config: string | null;
  }[];
  readonly installed: Readonly<Record<string, object>>;
  readonly lists: readonly {
    readonly text: string;
    readonly states: readonly (readonly [string, string])[];
    /** The permission and the time limit of those that can be used. */
    readonly limits: readonly (readonly [string, number])[];
    readonly ids: readonly string[];
    readonly said: readonly string[];
  }[];
  /** "$F" stands for the folder of the session. */
  readonly files: {
    readonly made: readonly string[];
    readonly links: Readonly<Record<string, string>>;
    readonly rows: readonly { readonly content: string; readonly path: string | null }[];
  };
  readonly variables: { readonly all: readonly string[]; readonly given: readonly (readonly [readonly string[], readonly string[]])[] };
  readonly secrets: readonly { readonly values: readonly string[]; readonly texts: readonly (readonly [string, string])[] }[];
  readonly said: readonly { readonly mark: "ok" | "note" | "FAIL" | "text"; readonly text: string; readonly said: string; readonly failures: number }[];
  /** One of: what a command line asks for, what it only shows, and with what words it is refused. */
  readonly lines: readonly {
    readonly words: readonly string[];
    readonly asked?: readonly [string, string | null, string | null];
    readonly shown?: string;
    readonly refusal?: string;
  }[];
}

export const pluginVectors = JSON.parse(readFileSync(join(import.meta.dirname, "plugin_vectors.json"), "utf8")) as PluginVectors;

/** Without what comes after "is not valid JSON": those are the words of whoever reads it. */
export function told(problem: string): string {
  return problem.replace(/(is not valid JSON): .*/gs, "$1");
}

/** The fields of a manifest, and what the program does: see speaker(). */
export interface PluginGiven {
  readonly script?: string;
  readonly [field: string]: unknown;
}

/** Writes plugins/<name>/ and returns its folder. */
export function writePlugin(folder: string, name: string, { script = "exit 0", ...fields }: PluginGiven = {}): string {
  const place = join(folder, "plugins", name);
  mkdirSync(place, { recursive: true });
  speakerIn(join(place, "run.sh"), script);
  const manifest = { api: 1, name, version: "0.1.0", cmd: "/bin/sh", args: ["run.sh"], targets: ["one", "two"], ...fields };
  writeFileSync(join(place, "plugin.json"), JSON.stringify(manifest));
  return place;
}

/** The entries of plugins.json; a name stands for one with the permission to work. */
export function enable(folder: string, ...entries: readonly (string | object)[]): void {
  const rows = entries.map((entry) => (typeof entry === "string" ? { name: entry, permission: "work" } : entry));
  writeFileSync(join(folder, "plugins.json"), JSON.stringify(rows));
}
