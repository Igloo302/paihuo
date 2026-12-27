/** What the Core is made of: what whoever starts paihuo gives it, and what it works with. */

import { homedir } from "node:os";
import { join } from "node:path";

import { systemClock } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { Agents } from "../os/process.ts";
import { Queue } from "../os/queue.ts";
import type { AcpSession } from "./acp-session.ts";
import { Batches } from "./batches.ts";
import type { Programs } from "./conversations.ts";
import { Folders } from "./folders.ts";
import { Handoffs } from "./handoffs.ts";
import { Island } from "./island.ts";
import { Logs } from "./logs.ts";
import { Places } from "./places.ts";
import { Plugins } from "./plugins.ts";
import { sayOnStderr } from "./store.ts";
import type { StoreParts } from "./store.ts";
import { Targets } from "./targets.ts";
import { Transcripts } from "./transcript.ts";
import { Turns } from "./turns.ts";

/** So many commands of cli: targets run at the same time. */
const COMMANDS_MAX = 4;
/** So many sessions with agents that stay between their turns, of acp: targets and plugins together. */
const SESSIONS_MAX = 4;

export interface CoreParts extends StoreParts {
  /** With registry.json, logs/ and the config files. Its lock has to be ours already. */
  readonly folder: string;
  /** Of the user; by default as the system says. */
  readonly home?: string;
  /** Sessions without activity for so many days are removed; 0 keeps all of them. */
  readonly keepDays: number;
  /** Where agents keep their conversations; by default in the folder of the user. */
  readonly programs?: Programs;
  /** The only folders in which tasks may run; without them, that of the user but for its private parts. */
  readonly folders?: readonly string[] | null;
  /** The variables of paihuo, which the agents get too; by default none. */
  readonly environment?: Readonly<Record<string, string | undefined>>;
}

/** All that does not need the sessions, which have to be read first. */
export interface Tools {
  readonly clock: Clock;
  readonly say: (line: string) => void;
  /** The variables that agents get, but for the tokens of others. */
  readonly environment: Readonly<Record<string, string | undefined>>;
  readonly logs: Logs;
  readonly targets: Targets;
  readonly plugins: Plugins;
  readonly handoffs: Handoffs;
  readonly transcripts: Transcripts;
  readonly folders: Folders;
  readonly island: Island;
  readonly agents: Agents;
  /** Those of cli: targets. */
  readonly turns: Turns;
  /** The sessions whose agent stays between their turns. */
  readonly places: Places<AcpSession>;
  readonly batches: Batches;
  /** One request after the other for each session. */
  readonly queue: Queue;
}

export function toolsFor(parts: CoreParts): Tools {
  const { folder, home = homedir(), environment = {}, folders: roots = null } = parts;
  const { clock = systemClock, say = sayOnStderr } = parts;
  const [logs, targets, plugins, handoffs] = [new Logs(folder), new Targets(folder, home, say), new Plugins(folder, home, say), new Handoffs(folder)];
  const { programs = { claude: join(home, ".claude"), codex: join(home, ".codex") } } = parts;
  return {
    ...{ clock, say, environment, logs, targets, plugins, handoffs },
    transcripts: new Transcripts({ logs, targets, plugins, handoffs, programs, clock }),
    folders: new Folders({ base: folder, home, roots, environment }),
    island: new Island(home),
    ...{ agents: new Agents(clock), batches: new Batches(), queue: new Queue(), turns: new Turns("cli", COMMANDS_MAX, clock) },
    places: new Places({ kind: "acp", most: SESSIONS_MAX, clock, say }),
  };
}
