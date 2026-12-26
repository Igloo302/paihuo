/**
 * What paihuo does, for whoever asks: HTTP and MCP today, later A2A and an inbox.
 *
 * Nothing here knows how a request gets in. Of the agents, those of cli: targets can be started; the
 * others come with their own steps.
 */

import { homedir } from "node:os";
import { join } from "node:path";

import { endForAll, systemClock } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import type { JsonObject } from "../os/json.ts";
import { Agents } from "../os/process.ts";
import { Queue } from "../os/queue.ts";
import { strip } from "../os/text.ts";
import { refusal } from "./answer.ts";
import type { Answer, Caller } from "./answer.ts";
import { archive } from "./archive.ts";
import { Batches, startBatch, waitForBatch } from "./batch.ts";
import type { BatchParts, BatchQuestion } from "./batch.ts";
import { CleanUp } from "./cleanup.ts";
import { Cli } from "./cli.ts";
import type { CoreParts } from "./core-parts.ts";
import { Folders } from "./folders.ts";
import { Handoffs } from "./handoffs.ts";
import { Island, listOf } from "./island.ts";
import type { IslandQuestion } from "./island.ts";
import { Logs } from "./logs.ts";
import { entryNow, needsSomething, nodeProblem, rowsOf, sessionOf, sidOf, sidProblem } from "./session.ts";
import { settleSessions } from "./settle.ts";
import { conclusionAnswer, showAnswer } from "./show.ts";
import type { ShowQuestion } from "./show.ts";
import { Store, sayOnStderr } from "./store.ts";
import { Targets } from "./targets.ts";
import { sendText, startTask, stopSession } from "./tasks.ts";
import type { StartQuestion } from "./tasks.ts";
import { Transcripts, transcriptQuestion } from "./transcript.ts";
import { Turns } from "./turns.ts";
import { wait } from "./wait.ts";
import type { WaitQuestion } from "./wait.ts";

export { laterAnswer } from "./answer.ts";
export type { Answer, Caller } from "./answer.ts";
export type { BatchQuestion } from "./batch.ts";
export { ISLAND } from "./island.ts";
export type { IslandQuestion } from "./island.ts";
export type { Programs } from "./conversations.ts";
export type { CoreParts } from "./core-parts.ts";
export type { ShowQuestion } from "./show.ts";
export type { StartQuestion } from "./tasks.ts";
export { SIDS_MAX, WAIT_MAX_SEC } from "./wait.ts";
export type { WaitQuestion } from "./wait.ts";

/** So many commands of cli: targets run at the same time. */
const COMMANDS_MAX = 4;
const STOPPED = "paihuo stopped";

/** What there is as soon as the sessions are settled. */
interface Opened {
  readonly store: Store;
  readonly cli: Cli;
}

export class Core {
  readonly #parts: CoreParts;
  readonly #clock: Clock;
  readonly #say: (line: string) => void;
  readonly #logs: Logs;
  readonly #targets: Targets;
  readonly #handoffs: Handoffs;
  readonly #transcripts: Transcripts;
  readonly #folders: Folders;
  readonly #island: Island;
  readonly #agents: Agents;
  readonly #turns: Turns;
  readonly #batches = new Batches();
  /** One request after the other for each session. */
  readonly #queue = new Queue();
  /** Null if paihuo ends before it is there. */
  readonly #begun = Promise.withResolvers<Opened | null>();
  /** paihuo ends, and with it all waits. */
  readonly #ending = endForAll();
  #cleanUp: CleanUp | null = null;

  /** Makes the files that are missing. It does not touch the sessions: the port may be taken. */
  static async prepare(parts: CoreParts): Promise<Core> {
    const core = new Core(parts);
    await core.#logs.prepare();
    await core.#handoffs.prepare();
    await core.#targets.prepare();
    await core.#targets.a2a(); // It warns of tokens.
    await core.#targets.tokenNames(); // From now on they are known, whatever becomes of the files.
    return core;
  }

  private constructor(parts: CoreParts) {
    const { home = homedir(), environment = {}, folders = null } = parts;
    this.#parts = parts;
    this.#clock = parts.clock ?? systemClock;
    this.#say = parts.say ?? sayOnStderr;
    this.#logs = new Logs(parts.folder);
    this.#targets = new Targets(parts.folder, home, this.#say);
    this.#handoffs = new Handoffs(parts.folder);
    const programs = parts.programs ?? { claude: join(home, ".claude"), codex: join(home, ".codex") };
    const own = { logs: this.#logs, targets: this.#targets, handoffs: this.#handoffs };
    this.#transcripts = new Transcripts({ ...own, programs, clock: this.#clock });
    this.#folders = new Folders({ base: parts.folder, home, roots: folders, environment });
    this.#island = new Island(home);
    this.#agents = new Agents(this.#clock);
    this.#turns = new Turns("cli", COMMANDS_MAX, this.#clock);
    this.#begun.promise.catch(() => undefined); // begin() tells it to its caller.
  }

  /**
   * Reads the sessions, settles what a stop or a crash has left, and removes old ones. Questions
   * that come earlier wait for that. If it fails, paihuo must not go on.
   */
  async begin(): Promise<void> {
    let store: Store | null = null;
    try {
      store = await Store.open(join(this.#parts.folder, "registry.json"), this.#parts);
      await settleSessions(store, this.#logs, this.#clock, this.#say);
      await store.saved();
      const parts = { store, logs: this.#logs, queue: this.#queue, clock: this.#clock, say: this.#say };
      this.#cleanUp = new CleanUp({ ...parts, handoffs: this.#handoffs, keepDays: this.#parts.keepDays });
      await this.#cleanUp.begin();
      const agents = { agents: this.#agents, turns: this.#turns, environment: this.#parts.environment ?? {} };
      this.#begun.resolve({ store, cli: new Cli({ ...parts, ...agents, targets: this.#targets, folders: this.#folders }) });
    } catch (error) {
      this.#begun.reject(error);
      await store?.end(); // Else it would go on trying, and the program would not end.
      throw error;
    }
  }

  /**
   * Ends everything that runs, side by side, and starts nothing more. Afterwards the sessions say
   * so, and whoever has waited for one of them is told.
   */
  async stopAgents(): Promise<void> {
    this.#cleanUp?.end();
    await this.#turns.endAll(STOPPED);
    await this.#agents.endAll(); // None should be left. If one is, it must not outlive us.
  }

  /**
   * The end is near, and no more old sessions go. Whoever still waits for begin() or for a turn is
   * told so. A turn that is ended before this is told as it has ended.
   */
  giveUp(): void {
    this.#cleanUp?.end();
    this.#ending.abort();
    this.#begun.resolve(null);
  }

  /** Writes what is not on the disk yet. Call it when no answer is under way any more. */
  async end(): Promise<void> {
    this.giveUp();
    const opened = await this.#begun.promise.catch(() => null); // begin() has told its caller why.
    await opened?.store.end();
  }

  /** How many targets the config files have. It needs no key, so it says nothing else. */
  counts(): Promise<{ readonly acp: number; readonly cli: number; readonly a2a: number }> {
    return this.#targets.counts();
  }

  /**
   * Whether an `acp:` or `cli:` target of this machine has this id. It needs no key either: whoever
   * asks for the card of an agent knows its name.
   */
  hasAgent(id: string): Promise<boolean> {
    return this.#targets.hasAgent(id);
  }

  targets(caller: Caller): Promise<Answer> {
    return this.#with(caller, async () => listOf({ folders: [], targets: await this.#targets.rows() }));
  }

  sessions(caller: Caller): Promise<Answer> {
    return this.#with(caller, async ({ store }) => listOf({ sessions: rowsOf(store) }));
  }

  /** The sessions that need something from the user. */
  pending(caller: Caller): Promise<Answer> {
    return this.#with(caller, async ({ store }) => {
      return listOf({ sessions: rowsOf(store).filter((row) => needsSomething(row["attention"])) });
    });
  }

  show(caller: Caller, { sid: given, limit, offset, extract }: ShowQuestion): Promise<Answer> {
    return this.#about(caller, given, async ({ store }, sid) => {
      if (extract !== "" && extract !== "result") return refusal(400, "extract must be result");
      const entry = sid === null ? undefined : entryNow(store, sid);
      if (sid === null || entry === undefined) return extract ? this.#island.conclusion() : this.#island.show();
      const isRunning = store.isRunning(sid);
      if (extract) return conclusionAnswer(sid, entry, this.#logs, isRunning);
      return showAnswer(sid, entry, this.#logs, isRunning, limit, offset);
    });
  }

  /**
   * Hands out a task. It answers as soon as the session is on the disk, and the task goes on if
   * nobody waits for that any more.
   */
  start(caller: Caller, question: StartQuestion): Promise<Answer> {
    return this.#with(caller, (opened) => startTask(this.#taskParts(opened), question));
  }

  /** The same for a batch, as far as there is one. It may also wait for the end. */
  startBatch(caller: Caller, question: BatchQuestion): Promise<Answer> {
    return this.#with(caller, (opened) => {
      return startBatch(this.#taskParts(opened), caller, question, (who, what) => this.wait(who, what));
    });
  }

  /** The next message in a session. */
  send(caller: Caller, { sid, text }: { readonly sid: string; readonly text: string }): Promise<Answer> {
    return this.#with(caller, async (opened) => {
      return nodeProblem(opened.store, strip(sid)) ?? (await sendText(this.#taskParts(opened), strip(sid), text));
    });
  }

  /** Ends the turn of a session, with everything that its agent has started. */
  stop(caller: Caller, sid: string): Promise<Answer> {
    return this.#with(caller, async (opened) => {
      return nodeProblem(opened.store, strip(sid)) ?? (await stopSession(this.#taskParts(opened), strip(sid)));
    });
  }

  /** Answers when the turns are over or the time is up. Fails with the reason of `caller.gone`. */
  wait(caller: Caller, question: WaitQuestion): Promise<Answer> {
    return this.#with(caller, ({ store }) => {
      const parts = { store, clock: this.#clock, island: this.#island, ending: this.#ending.signal };
      const batch = "run" in question ? this.#batches.get(question.run) : undefined;
      return batch === undefined ? wait(parts, caller, question) : waitForBatch(parts, caller, batch, question);
    });
  }

  archive(caller: Caller, sid: string): Promise<Answer> {
    return this.#about(caller, sid, async ({ store, cli }, found) => {
      if (found === null) return this.#island.command();
      const parts = { store, cli, logs: this.#logs, queue: this.#queue };
      return archive({ ...parts, clock: this.#clock, say: this.#say }, found);
    });
  }

  /**
   * Writes one conversation that the caller names into a file, and tells where it is. The fields
   * are those of a body or of the arguments of a tool, as they came: `sid`, or `target` and
   * `native_id`.
   */
  transcript(caller: Caller, fields: JsonObject): Promise<Answer> {
    return this.#with(caller, async () => {
      const question = transcriptQuestion(fields);
      if ("status" in question) return question;
      if ("target" in question) return this.#transcripts.ofNative(question.target, question.nativeId);
      return this.#about(caller, question.sid, ({ store }, sid, asked) => this.#transcripts.ofSid(store, sid, asked));
    });
  }

  /** Only sessions of Vibe Island have that. Which of the two it is counts when there is a bridge. */
  resume(caller: Caller, _command: "resume" | "restart", sid: string): Promise<Answer> {
    return this.#about(caller, sid, async ({ store }, _full, asked) => {
      const found = sessionOf(store, asked);
      return found === null ? this.#island.command() : refusal(400, `${found.kind} session cannot resume or restart`);
    });
  }

  /** For everything else that only Vibe Island has. The question counts when there is a bridge. */
  island(caller: Caller, _question: IslandQuestion): Promise<Answer> {
    return this.#with(caller, async () => this.#island.command());
  }

  #taskParts({ store, cli }: Opened): BatchParts {
    return { store, cli, targets: this.#targets, island: this.#island, queue: this.#queue, batches: this.#batches };
  }

  async #with(caller: Caller, work: (opened: Opened) => Promise<Answer>): Promise<Answer> {
    if (caller.may !== "all") return refusal(403, "not allowed");
    const opened = await this.#begun.promise;
    return opened === null ? refusal(503, "paihuo is stopping") : work(opened);
  }

  /** Finds the session of a sid. `work` gets null if only Vibe Island may know it, and what was asked for. */
  #about(
    caller: Caller,
    given: string,
    work: (opened: Opened, sid: string | null, asked: string) => Promise<Answer>,
  ): Promise<Answer> {
    return this.#with(caller, async (opened) => {
      const { store } = opened;
      const asked = strip(given);
      if (asked === "") return refusal(400, "sid required");
      return nodeProblem(store, asked) ?? sidProblem(store, asked) ?? (await work(opened, sidOf(store, asked), asked));
    });
  }
}
