/** Stand-ins for Vibe Island: nobody here starts the real one, or looks whether it is there. */

import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { TestContext } from "node:test";

import { Core } from "../src/core/core.ts";
import type { Answer, Caller, CoreParts, StartQuestion } from "../src/core/core.ts";
import type { IslandCommand, Limits, Said } from "../src/core/island-program.ts";
import { isAppClosed } from "../src/core/island-words.ts";
import type { HandClock } from "../src/os/clock.ts";
import { passing } from "./acp-help.ts";
import { installation } from "./core-help.ts";
import { joined } from "./help.ts";
import type { Parts, Short } from "./help.ts";

interface Vector {
  /** Its number in `said`. */
  readonly said: number;
  readonly app: "open" | "closed" | "unknown";
  readonly status: number;
  readonly body: Exclude<Short, null>;
  /** registry.json, if that has changed. */
  readonly after?: string;
}

export interface IslandVectors {
  readonly registry: string;
  /** What the command has said: its exit code, stdout, stderr, and whether it was ended because it took too long. */
  readonly said: readonly (readonly [number, Parts, string, boolean])[];
  readonly programs: readonly { readonly programs: string; readonly fields: { readonly island?: string; readonly hint?: string } }[];
  readonly cases: readonly {
    readonly ask: string;
    /** Its words, and the seconds that it has. */
    readonly asked: readonly (readonly [readonly string[], number])[];
    readonly answers: readonly Vector[];
  }[];
}

export const islandVectors = JSON.parse(readFileSync(join(import.meta.dirname, "island_vectors.json"), "utf8")) as IslandVectors;

export const says = (stdout: string | object, more: Partial<Said> = {}): Said => {
  return { exit: 0, stdout: typeof stdout === "string" ? stdout : JSON.stringify(stdout), stderr: "", isLate: false, ...more };
};
export const FAILS = says("", { exit: 1, stderr: "no app" });
export const LATE = says("", { exit: 124, stderr: "island timed out after 60s", isLate: true });

/** What a stand-in says to each question, at once or later. */
export type Script = (words: readonly string[], limits: Limits) => Said | Promise<Said | null>;

/** A command that is only a function. */
export class HandCommand implements IslandCommand {
  readonly asked: (readonly [readonly string[], number])[] = [];
  script: Script;
  /** The programs that run. */
  programs = "";
  /** How often somebody wanted to know them. */
  looks = 0;
  hasGone = false;

  constructor(script: Script = () => FAILS) {
    this.script = script;
  }

  async isThere(): Promise<boolean> {
    return !this.hasGone;
  }

  async ask(words: readonly string[], limits: Limits = {}): Promise<Said | null> {
    this.asked.push([words, limits.seconds ?? 60]);
    return this.script(words, limits);
  }

  async isAppClosed(): Promise<boolean> {
    this.looks += 1;
    return !this.hasGone && isAppClosed(this.programs);
  }

  async end(): Promise<void> {}
}

export const SID = "0f1e2d3c-4b5a-4978-8a6b-9c0d1e2f3a4b";
export const me: Caller = { hop: false, may: "all", gone: new AbortController().signal };
const TASK: StartQuestion = { target: "claude", text: "x", report: false, run: null, folder: null, model: null, effort: null };

/** A Core with such a command, and a clock that the test moves. */
export async function withIsland(t: TestContext, script?: Script, more: Partial<CoreParts> = {}, registry: string | object | null = null) {
  const place = installation(t, registry);
  const { folder, clock, say } = place;
  const command = new HandCommand(script);
  const core = await Core.prepare({ folder, home: "/nonexistent", keepDays: 0, clock, say, environment: {}, island: command, ...more });
  await core.begin();
  t.after(() => passing(clock, core.stopAgents().then(() => core.end()), 200));
  const saved = () => JSON.parse(place.readRegistry()) as { runs: Record<string, object[]>; sessions: Record<string, Record<string, unknown>> };
  const start = (task: Partial<StartQuestion> = {}): Promise<Answer> => core.start(me, { ...TASK, ...task });
  /** Lets so many seconds pass, and gives everybody who wakes meanwhile the time for what he does. */
  const pass = async (seconds: number, by: HandClock = clock): Promise<void> => {
    for (let left = seconds; left > 0; left -= 0.5) {
      await by.advance(Math.min(left, 0.5) * 1000);
      for (let round = 0; round < 5; round += 1) await new Promise((resolve) => setImmediate(resolve));
    }
  };
  return { ...place, command, core, start, pass, entries: () => saved().sessions, runs: () => saved().runs };
}

/** The one of a vector. */
export function sayingAs([exit, stdout, stderr, isLate]: IslandVectors["said"][number]): Said {
  return { exit, stdout: joined(stdout), stderr, isLate };
}

/** A script of the shell in the place of the command, in the folder of a user. "$1" is the first word after --json. */
export function writeIsland(home: string, script: string): string {
  const path = join(home, ".vibe-island/bin/island");
  mkdirSync(join(home, ".vibe-island/bin"), { recursive: true });
  writeFileSync(path, `#!/bin/sh\nhere=\${0%/*}; shift\n${script}\n`, { mode: 0o755 });
  return path;
}

/** For Pair.island(). It has a session for each task, and says of them what the test has put into its files. */
export const ISLAND = `case "$1 $2" in
  "start --list") cat "$here/targets";;
  "start none") echo "no such target" >&2; exit 2;;
  start*) n=$(cat "$here/count" 2>/dev/null || echo 0); echo $((n+1)) > "$here/count"; printf '{"session": {"id": "isl-00000%s"}, "in": "%s"}' "$((n+1))" "$PWD";;
  sessions*) cat "$here/sessions";;
  show*) cat "$here/show-$2" 2>/dev/null || { echo "no session $2" >&2; exit 4; };;
  *) env | sed 's/=.*//' | grep -E '^(HOME|PAIHUO_.*|TEST_KEPT|FAR_TOKEN)$' | sort | tr '\\n' ' '; printf '<%s>' "$@";;
esac`;
/** The sid of the session with this number. */
export const isl = (n: number): string => `isl-00000${n}`;
export const islandRow = (sid: string, activity: string, more: object = {}): object => ({ sid, agent: { name: "claude" }, activity, preview: { user: "fix it" }, createdAt: "2026-12-24T01:02:03Z", ...more });
