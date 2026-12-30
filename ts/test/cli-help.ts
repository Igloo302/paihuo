/** What the tests of cli: targets need: stand-ins for agents, and what runs them. */

import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { TestContext } from "node:test";

import type { ArchiveParts } from "../src/core/archive.ts";
import { Cli } from "../src/core/cli.ts";
import type { CliParts } from "../src/core/cli.ts";
import { Folders } from "../src/core/folders.ts";
import { Logs } from "../src/core/logs.ts";
import { Store } from "../src/core/store.ts";
import type { StoreParts } from "../src/core/store.ts";
import { Targets } from "../src/core/targets.ts";
import { Turns } from "../src/core/turns.ts";
import { systemClock } from "../src/os/clock.ts";
import { isJsonObject } from "../src/os/json.ts";
import type { JsonValue } from "../src/os/json.ts";
import { Agents } from "../src/os/process.ts";
import { Queue } from "../src/os/queue.ts";
import { installation } from "./core-help.ts";
import type { Installation } from "./core-help.ts";
import type { Digest, Parts } from "./help.ts";
import { until } from "./help.ts";

export interface CliVectors {
  readonly now: number;
  readonly limits: Readonly<Record<"CLI_MAX_CONCURRENT" | "CLI_STOP_WAIT_SEC" | "CLI_TURN_HARD_SEC" | "FOLDER_MAX_CHARS", number>>;
  readonly words: Readonly<Record<"REPORT_SUFFIX" | "SESSION_STAYS" | "RUNS_ON" | "NO_FOLDER", string>>;
  readonly suffixes: readonly (readonly [string, string])[];
  readonly prompts: readonly string[];
  readonly commands: readonly {
    readonly config: Target;
    readonly later: boolean;
    readonly session: string;
    /** For each of the prompts. */
    readonly args: readonly (readonly string[])[];
  }[];
  readonly outcomes: readonly {
    readonly config: Target;
    readonly out: string | Parts;
    readonly err: string | Parts;
    readonly ends: readonly {
      readonly stopped: string | null;
      readonly late: boolean;
      readonly code: number | null;
      readonly fields: string;
    }[];
  }[];
  readonly ids: readonly { readonly text: string; readonly path: string; readonly id: string | null }[];
  readonly inbound: readonly {
    readonly entry: string;
    readonly fields: string;
    readonly logs: Readonly<Record<string, string>>;
    readonly after: string;
    readonly left: readonly string[];
  }[];
  readonly starts: readonly {
    readonly json: string;
    readonly asked: {
      readonly name: string;
      readonly text: string;
      readonly run: string | null;
      readonly folder: string | null;
      readonly ignored: readonly string[] | null;
    } | null;
    readonly error: string | null;
  }[];
  readonly batches: readonly {
    readonly json: string;
    readonly asked: {
      readonly run: string | null;
      readonly most: number;
      /** Seconds of the wait, if one is wanted. */
      readonly timeout: number | null;
      readonly tasks: readonly {
        readonly id: string;
        readonly target: string;
        readonly text: string;
        readonly folder: string | null;
        readonly model: string | null;
        readonly effort: string | null;
        readonly report: boolean | null;
        /** Seconds for the turn of the task. */
        readonly limit: number | null;
      }[];
    } | null;
    readonly error: string | null;
  }[];
  readonly sends: readonly { readonly json: string; readonly asked: readonly string[] | null; readonly error: string | null }[];
}
export type { Digest };

export const CLI_VECTORS_FILE = join(import.meta.dirname, "cli_vectors.json");
export const cliVectors = JSON.parse(readFileSync(CLI_VECTORS_FILE, "utf8")) as CliVectors;

/** An entry of cli-targets.json. With `script`, that is what its command does: see writeTargets(). */
export interface Target {
  readonly name: string;
  readonly script?: string;
  readonly [field: string]: unknown;
}

/** A target that runs a script of the shell. "$1" is the prompt. */
export function shell(name: string, script: string, more: object = {}): Target {
  return { name, script, args: ["{prompt}"], extract: "last-line", ...more };
}

/** One that can go on: "$1" is --new or --resume, "$2" the id and "$3" the prompt. */
export function talker(name: string, script: string, more: object = {}): Target {
  return shell(name, script, { args: ["{session}", "{prompt}"], new: ["--new", "{id}"], resume: ["--resume", "{id}"], ...more });
}

/** The scripts go into files: in the config, a word with a slash is taken for a path. */
export function writeTargets(folder: string, targets: readonly Target[]): void {
  const entries = targets.map(({ script, args = [], ...others }) => {
    if (script === undefined) return { args, ...others };
    const path = join(folder, `${others.name}.sh`);
    writeFileSync(path, script);
    return { cmd: "/bin/sh", args: [path, ...(args as string[])], ...others };
  });
  writeFileSync(join(folder, "cli-targets.json"), JSON.stringify(entries));
}

export interface Runner extends Installation {
  readonly store: Store;
  readonly cli: Cli;
  readonly parts: CliParts;
  /** Starts a task and returns its sid; it has to begin. */
  start(name: string, text?: string, more?: { readonly run?: string; readonly folder?: string }): Promise<string>;
  /** Waits for the end of the turn, and returns the entry as it is then. */
  over(sid: string): Promise<Record<string, JsonValue>>;
  field(sid: string, name: string): JsonValue | undefined;
}

export interface RunnerOptions extends StoreParts {
  readonly registry?: object;
  readonly environment?: Readonly<Record<string, string | undefined>>;
  readonly roots?: readonly string[] | null;
  /** So many turns at the same time. */
  readonly most?: number;
}

/** What core.ts puts together, on a Store and with processes of its own. The test ends all of them. */
export async function runner(t: TestContext, targets: readonly Target[], options: RunnerOptions = {}): Promise<Runner> {
  const { registry = {}, environment = process.env, roots = null, most = 4, ...storeParts } = options;
  let end = async (): Promise<void> => undefined;
  t.after(() => end()); // Before the folder goes, or a last look at logs/ would bring it back.
  const place = installation(t, registry);
  const clock = storeParts.clock ?? systemClock;
  const { folder, say } = place;
  writeTargets(folder, targets);
  const store = await Store.open(place.registry, { clock, say, ...storeParts });
  const [turns, agents] = [new Turns("cli", most, clock), new Agents(clock)];
  const parts: CliParts = {
    ...{ store, logs: new Logs(folder), targets: new Targets(folder, folder, say), queue: new Queue(), clock, say },
    ...{ folders: new Folders({ base: folder, home: folder, roots, environment }), turns, agents, environment },
  };
  const cli = new Cli(parts);
  end = async () => {
    await turns.endAll("test over");
    await agents.endAll();
    await store.end();
  };
  const field = (sid: string, name: string): JsonValue | undefined => store.get(sid)?.get(name);
  return {
    ...{ ...place, store, cli, parts, field },
    async start(name, text = "hello", { run = null, folder: named = null } = {}) {
      const { status, body } = await cli.start({ name, text, run, folder: named });
      if (status !== 200) throw new Error(`${name}: ${status} ${JSON.stringify(body)}`);
      return String(body["sid"]);
    },
    async over(sid) {
      await until(`the end of ${sid}`, () => !cli.runs(sid), 30_000);
      return Object.fromEntries(store.get(sid) ?? []);
    },
  };
}

/** Who runs nothing, for archive(). */
export const nobody: ArchiveParts["a2a"] = { runs: () => false, end: async () => false, runsOn: async () => false, withdraw: async () => undefined };

/** A runner only for those who need one that runs nothing. */
export function idleCli(place: Installation, store: Store, queue: Queue): Cli {
  const { folder, clock, say } = place;
  return new Cli({
    ...{ store, logs: new Logs(folder), targets: new Targets(folder, folder, say), queue, clock, say, environment: {} },
    ...{ turns: new Turns("cli", 4, clock), agents: new Agents(clock) },
    folders: new Folders({ base: folder, home: folder, roots: null, environment: {} }),
  });
}

/** A value of an entry as plain JavaScript, to compare it with JSON.parse(). */
export function plain(value: unknown): unknown {
  if (isJsonObject(value as JsonValue)) return Object.fromEntries([...(value as Map<string, unknown>)].map(([key, item]) => [key, plain(item)]));
  return Array.isArray(value) ? value.map(plain) : value;
}
