/** What the Core is made of: what whoever starts paihuo gives it, and what it works with. */

import { homedir } from "node:os";
import { join } from "node:path";

import { systemClock } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { Agents } from "../os/process.ts";
import { runningPrograms } from "../os/programs.ts";
import { Queue } from "../os/queue.ts";
import { A2a } from "./a2a.ts";
import type { A2aTurn } from "./a2a-turn.ts";
import { Acp } from "./acp.ts";
import type { AcpSession } from "./acp-session.ts";
import { Batches } from "./batches.ts";
import { Cli } from "./cli.ts";
import { ClientTasks } from "./client-tasks.ts";
import { ControlPlane } from "./control-plane.ts";
import type { Programs } from "./conversations.ts";
import { Folders } from "./folders.ts";
import { Handoffs } from "./handoffs.ts";
import { Island } from "./island.ts";
import { IslandProgram } from "./island-program.ts";
import type { IslandCommand } from "./island-program.ts";
import { Logs } from "./logs.ts";
import { NodeSessions } from "./node-sessions.ts";
import { Nodes } from "./nodes.ts";
import { Places } from "./places.ts";
import { Plugins } from "./plugins.ts";
import type { OwnKey } from "./remote.ts";
import { sayOnStderr } from "./store.ts";
import type { Store, StoreParts } from "./store.ts";
import { Targets } from "./targets.ts";
import { Transcripts } from "./transcript.ts";
import { Turns } from "./turns.ts";

/** So many commands of cli: targets run at the same time. */
const COMMANDS_MAX = 4;
/** So many sessions with agents that stay between their turns, of acp: targets and plugins together. */
const SESSIONS_MAX = 4;
/** So many turns with a2a: targets. A session without one needs no place. */
const REMOTES_MAX = 4;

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
  /** What must never be sent to another machine as a token; by default there is none. */
  readonly ownKey?: OwnKey;
  /** The command of Vibe Island; by default the one in the folder of the user. */
  readonly island?: IslandCommand;
  /** The paths of all programs that run, to see whether its app is among them; by default as the system says. */
  readonly running?: () => Promise<string>;
}

/** All that does not need the sessions, which have to be read first. */
export interface Tools {
  /** Of paihuo and of the user. */
  readonly folder: string;
  readonly home: string;
  readonly ownKey: OwnKey | null;
  readonly clock: Clock;
  readonly say: (line: string) => void;
  /** The variables that agents get, but for the tokens of others. */
  readonly environment: Readonly<Record<string, string | undefined>>;
  readonly logs: Logs;
  readonly targets: Targets;
  /** The other machines. What is done with their sessions is in `far` of Opened. */
  readonly nodes: Nodes;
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
  /** The turns with a2a: targets. */
  readonly remotes: Places<A2aTurn>;
  readonly batches: Batches;
  readonly control: ControlPlane;
  /** One request after the other for each session. */
  readonly queue: Queue;
}

export function toolsFor(parts: CoreParts): Tools {
  const { folder, home = homedir(), environment = {}, folders: roots = null, ownKey = null } = parts;
  const { clock = systemClock, say = sayOnStderr, running = runningPrograms } = parts;
  const [logs, targets, plugins, handoffs] = [new Logs(folder), new Targets(folder, home, say), new Plugins(folder, home, say, environment), new Handoffs(folder)];
  const { programs = { claude: join(home, ".claude"), codex: join(home, ".codex") } } = parts;
  const agents = new Agents(clock);
  const { island = new IslandProgram({ home, folder, targets, environment, agents, clock, running }) } = parts;
  return {
    ...{ folder, home, ownKey, clock, say, environment, logs, targets, plugins, handoffs, nodes: new Nodes(targets, say) },
    transcripts: new Transcripts({ logs, targets, plugins, handoffs, programs, clock }),
    folders: new Folders({ base: folder, home, roots, environment }),
    island: new Island(island, clock),
    ...{ agents, batches: new Batches(), control: new ControlPlane(environment), queue: new Queue(), turns: new Turns("cli", COMMANDS_MAX, clock) },
    places: new Places({ kind: "acp", most: SESSIONS_MAX, clock, say }),
    remotes: new Places({ kind: "a2a", most: REMOTES_MAX, clock, say }),
  };
}

/** Makes the files that are missing, and tells on stderr what is wrong with those that are there. */
export async function prepareFiles({ logs, handoffs, targets, plugins, nodes }: Tools): Promise<void> {
  await logs.prepare();
  await handoffs.prepare();
  await targets.prepare();
  await targets.a2a(); // It warns of tokens.
  await targets.tokenNames(); // From now on they are known, whatever becomes of the files.
  await plugins.prepare(); // It tells of mistakes in the list.
  await nodes.all(); // It warns of keys.
}

/** What there is as soon as the sessions are settled. */
export interface Opened {
  readonly store: Store;
  readonly acp: Acp;
  readonly cli: Cli;
  readonly a2a: A2a;
  readonly far: NodeSessions;
  readonly clientTasks: ClientTasks;
}

/** `ending` is aborted when paihuo ends. */
export function openedFor(tools: Tools, store: Store, ending: AbortSignal): Opened {
  const parts = { ...tools, store, ending };
  const agents = { store, acp: new Acp(parts), cli: new Cli(parts), a2a: new A2a(parts), far: new NodeSessions(parts) };
  return { ...agents, clientTasks: new ClientTasks({ ...parts, ...agents }) };
}
