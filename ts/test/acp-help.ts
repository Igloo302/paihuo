/** What the tests of acp: targets need: their vectors, and stand-ins for agents. */

import { readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import type { TestContext } from "node:test";

import { Acp, endSessions } from "../src/core/acp.ts";
import type { AcpParts } from "../src/core/acp.ts";
import type { AcpSession } from "../src/core/acp-session.ts";
import type { Answer } from "../src/core/answer.ts";
import { Folders } from "../src/core/folders.ts";
import { Logs } from "../src/core/logs.ts";
import { Places } from "../src/core/places.ts";
import type { Line } from "../src/core/places.ts";
import { Plugins } from "../src/core/plugins.ts";
import { Store } from "../src/core/store.ts";
import type { StoreParts } from "../src/core/store.ts";
import { Targets } from "../src/core/targets.ts";
import { HandClock, systemClock } from "../src/os/clock.ts";
import type { JsonValue } from "../src/os/json.ts";
import { Agents } from "../src/os/process.ts";
import { Queue } from "../src/os/queue.ts";
import { installation } from "./core-help.ts";
import type { Installation } from "./core-help.ts";
import { until } from "./help.ts";

type Limit =
  | "ACP_LINE_MAX" | "ACP_TURN_HARD_SEC" | "ACP_TURN_SILENCE_SEC" | "ACP_IDLE_TTL_SEC" | "ACP_MAX_CONCURRENT" | "ACP_INIT_TIMEOUT_SEC"
  | "ACP_REOPEN_SEC" | "ACP_REPLAY_QUIET_SEC" | "ACP_LEAVE_SEC" | "ACP_CANCEL_WAIT_SEC" | "ACP_WRITE_SEC" | "ACP_STDERR_MAX" | "ACP_STDERR_TAIL";

/** What is JSON in them stays a text: JSON.parse() would change it. */
export interface AcpVectors {
  readonly limits: Readonly<Record<Limit, number>>;
  readonly options: readonly { readonly options: string; readonly work: string | null; readonly readonly: string | null }[];
  readonly ways: readonly { readonly info: string; readonly ways: readonly string[] }[];
  readonly versions: readonly { readonly info: string; readonly said: string | null }[];
  readonly errors: readonly { readonly error: string; readonly said: string; readonly lost: boolean; readonly unknown: boolean }[];
  readonly logins: readonly { readonly methods: string; readonly said: string }[];
  readonly turns: readonly {
    readonly updates: string;
    readonly stop: string;
    readonly log: string;
    readonly tools: readonly string[];
    readonly fields: string;
  }[];
  /** Each byte of a line is a character. */
  readonly lines: readonly { readonly line: string; readonly message: string | null }[];
  readonly asked: readonly { readonly message: string; readonly answer: string | null }[];
}

export const acpVectors = JSON.parse(readFileSync(join(import.meta.dirname, "acp_vectors.json"), "utf8")) as AcpVectors;

/**
 * What a stand-in for an agent needs to speak ACP, as functions of the shell: that starts in a few
 * milliseconds. `hear` reads the next message, `result` and `error` answer it, `say` sends words.
 */
const SPEAKS = `
hear() { IFS= read -r line || exit 0; id=\${line#*'"id": '}; id=\${id%%,*}; }
send() { printf '%s\\n' "$1"; }
result() { send "{\\"id\\": $id, \\"result\\": $1}"; }
error() { send "{\\"id\\": $id, \\"error\\": {\\"code\\": $1, \\"message\\": \\"$2\\"}}"; }
update() { send "{\\"method\\": \\"session/update\\", \\"params\\": {\\"sessionId\\": \\"s\\", \\"update\\": {\\"sessionUpdate\\": $1}}}"; }
say() { update "\\"agent_message_chunk\\", \\"content\\": {\\"type\\": \\"text\\", \\"text\\": \\"$1\\"}"; }
over() { result "{\\"stopReason\\": \\"\${1:-end_turn}\\"}"; }
none='{}'
hello() { hear; result "{\\"protocolVersion\\": 1, \\"agentCapabilities\\": \${1:-$none}}"; }
open() { hello "$1"; hear; result '{"sessionId": "s"}'; hear; }
# For half a minute at most: a test run may be killed.
nap() { n=0; while [ $n -lt 300 ]; do sleep 0.1; n=$((n+1)); done; }
`;

/** The words of such an agent in a file, for the command "/bin/sh". */
export function speakerIn(path: string, script: string): string {
  writeFileSync(path, SPEAKS + script);
  return path;
}

export function speaker(folder: string, name: string, script: string): string {
  return speakerIn(join(folder, `acp-${name}.sh`), script);
}

/** Says one line, and ends its turn only when it is asked to. */
export const HANGS = 'open; mine=$id; say "on it\\\\n"; hear; id=$mine; over cancelled; hear';

/** An entry of acp-targets.json whose command is a stand-in, see speaker(). */
export interface Speaker {
  readonly script: string;
  readonly permission?: string;
  readonly timeout?: number;
}

/** By the names of the targets. Only a script is enough. */
export type Speakers = Readonly<Record<string, string | Speaker>>;

export function writeSpeakers(folder: string, speakers: Speakers, more: readonly object[] = []): void {
  const entries = Object.entries(speakers).map(([name, given]) => {
    const { script, ...fields } = typeof given === "string" ? { script: given } : given;
    return { name, cmd: "/bin/sh", args: [speaker(folder, name, script)], permission: "work", ...fields };
  });
  writeFileSync(join(folder, "acp-targets.json"), JSON.stringify([...entries, ...more]));
}

/** What a task may name beside its target and text. */
export interface More {
  readonly run?: string;
  readonly folder?: string;
  readonly model?: string;
  readonly effort?: string;
  readonly line?: Line;
}

export interface AcpRunner extends Omit<Installation, "said"> {
  readonly store: Store;
  readonly acp: Acp;
  readonly parts: AcpParts;
  /** Asks for a task and gives the answer. The target is "name" for one of acp:, or "plugin:name". */
  ask(target: string, text?: string, more?: More): Promise<Answer>;
  /** The same for one that has to begin. Returns its sid. */
  start(target: string, text?: string, more?: More): Promise<string>;
  /** Waits for the end of the turn, and returns the entry as it is then. */
  over(sid: string): Promise<Record<string, JsonValue>>;
  /** Waits until the agent has ended and the place is free. */
  left(sid: string): Promise<Record<string, JsonValue>>;
  field(sid: string, name: string): JsonValue | undefined;
  /** What the log of a session has. */
  said(sid: string): string;
  /** What paihuo has said on stderr. */
  readonly told: readonly string[];
}

export interface AcpOptions extends StoreParts {
  readonly registry?: object;
  readonly roots?: readonly string[] | null;
  readonly most?: number;
  readonly logs?: (folder: string) => Logs;
  /** Of paihuo; by default those of the test. */
  readonly environment?: Readonly<Record<string, string | undefined>>;
  /** How fast the time of a clock goes by that a test moves, see passing(). */
  readonly speed?: number;
}

/** What core.ts puts together, on a Store and with processes of its own. The test ends all of them. */
export async function acpRunner(t: TestContext, speakers: Speakers, options: AcpOptions = {}): Promise<AcpRunner> {
  const { registry = {}, roots = null, most = 4, logs = (folder) => new Logs(folder), speed = 1, environment = process.env, ...storeParts } = options;
  let end = async (): Promise<void> => undefined;
  t.after(() => end()); // Before the folder goes, or a last look at logs/ would bring it back.
  const place = installation(t, registry);
  const clock = storeParts.clock ?? systemClock;
  const { folder, say } = place;
  writeSpeakers(folder, speakers);
  const store = await Store.open(place.registry, { clock, say, ...storeParts });
  const [places, agents] = [new Places<AcpSession>({ kind: "acp", most, clock, say }), new Agents(clock)];
  const parts: AcpParts = {
    ...{ store, logs: logs(folder), targets: new Targets(folder, folder, say), plugins: new Plugins(folder, folder, say), queue: new Queue(), clock, say, places, agents },
    ...{ folders: new Folders({ base: folder, home: folder, roots, environment: {} }), environment },
  };
  const acp = new Acp(parts);
  end = async () => {
    const all = Promise.all([endSessions(places, "test over"), agents.endAll()]).then(() => store.end());
    await (clock instanceof HandClock ? passing(clock, all) : all);
  };
  const field = (sid: string, name: string): JsonValue | undefined => store.get(sid)?.get(name);
  const now = (sid: string): Record<string, JsonValue> => Object.fromEntries(store.get(sid) ?? []);
  /** With a clock that a test moves, time goes on while it waits. */
  const wait = async (what: string, check: () => boolean): Promise<void> => {
    await (clock instanceof HandClock ? passing(clock, until(what, check), speed) : until(what, check, 30_000));
  };
  const ask: AcpRunner["ask"] = (target, text = "hello", { run = null, folder: named = null, model = null, effort = null, line = null } = {}) => {
    const [name = "", kind = "acp"] = target.split(":").reverse();
    const asked = acp.start({ kind, name, text, run, folder: named, model, effort }, line);
    return clock instanceof HandClock ? passing(clock, asked) : asked;
  };
  return {
    ...{ ...place, told: place.said, store, acp, parts, field, ask },
    async start(target, text, more) {
      const { status, body } = await ask(target, text, more);
      if (status !== 200) throw new Error(`${target}: ${status} ${JSON.stringify(body)}`);
      return String(body["sid"]);
    },
    async over(sid) {
      await wait(`the end of a turn of ${sid}`, () => !store.isRunning(sid));
      return now(sid);
    },
    async left(sid) {
      await wait(`the end of ${sid}`, () => !acp.runs(sid));
      return now(sid);
    },
    said: (sid) => readFileSync(place.log(`${sid}.md`), "utf8"),
  };
}

/** Lets the time of a clock go by until something is done: as fast as it really does, or so many times faster. */
export async function passing<T>(clock: HandClock, work: Promise<T>, speed = 1): Promise<T> {
  let isOver = false;
  const over = work.finally(() => (isOver = true));
  over.catch(() => undefined);
  while (!isOver) {
    const before = performance.now();
    await new Promise((resolve) => setTimeout(resolve, 2));
    await clock.advance(speed * (performance.now() - before));
  }
  return over;
}
