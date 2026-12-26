/**
 * What paihuo does, for whoever asks: HTTP today, later MCP, A2A and an inbox.
 *
 * Nothing here knows how a request gets in. Until its step comes, everything that would start an
 * agent is missing; what can only be read is as in the Python version.
 */

import { homedir } from "node:os";
import { join } from "node:path";

import { systemClock } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { isTruthy, writeJson } from "../os/json.ts";
import type { JsonObject } from "../os/json.ts";
import { Queue } from "../os/queue.ts";
import { strip } from "../os/text.ts";
import { refusal } from "./answer.ts";
import type { Answer, Caller } from "./answer.ts";
import { archive } from "./archive.ts";
import { CleanUp } from "./cleanup.ts";
import type { Programs } from "./conversations.ts";
import type { Entry } from "./frozen.ts";
import { Handoffs } from "./handoffs.ts";
import { ISLAND, Island } from "./island.ts";
import type { IslandQuestion } from "./island.ts";
import { Logs } from "./logs.ts";
import { isOnNode, kindOf, kindOfSid, needsSomething, newestFirst, rowOf, sidOf, sidProblem } from "./session.ts";
import type { Row } from "./session.ts";
import { settleSessions } from "./settle.ts";
import { conclusionAnswer, showAnswer } from "./show.ts";
import { Store, sayOnStderr } from "./store.ts";
import type { StoreParts } from "./store.ts";
import { Targets } from "./targets.ts";
import { Transcripts, cannotReadYet, transcriptQuestion } from "./transcript.ts";

export type { Answer, Caller } from "./answer.ts";
export { ISLAND } from "./island.ts";
export type { IslandQuestion } from "./island.ts";
export type { Programs } from "./conversations.ts";

export interface CoreParts extends StoreParts {
  /** With registry.json, logs/ and the config files. Its lock has to be ours already. */
  readonly folder: string;
  /** Of the user; by default as the system says. */
  readonly home?: string;
  /** Sessions without activity for so many days are removed; 0 keeps all of them. */
  readonly keepDays: number;
  /** Where agents keep their conversations; by default in the folder of the user. */
  readonly programs?: Programs;
}

export interface ShowQuestion {
  readonly sid: string;
  /** How many of the newest lines; null for the usual number. Infinity is fine for both. */
  readonly limit: number | null;
  /** How many of them to leave out. */
  readonly offset: number;
  /** "result" for the conclusion only, "" for the output; anything else is refused. */
  readonly extract: string;
}

export class Core {
  readonly #parts: CoreParts;
  readonly #clock: Clock;
  readonly #say: (line: string) => void;
  readonly #logs: Logs;
  readonly #targets: Targets;
  readonly #handoffs: Handoffs;
  readonly #transcripts: Transcripts;
  readonly #island: Island;
  /** One request after the other for each session. */
  readonly #queue = new Queue();
  /** The sessions as soon as they are settled; null if paihuo ends before that. */
  readonly #begun = Promise.withResolvers<Store | null>();
  #cleanUp: CleanUp | null = null;

  /** Makes the files that are missing. It does not touch the sessions: the port may be taken. */
  static async prepare(parts: CoreParts): Promise<Core> {
    const core = new Core(parts);
    await core.#logs.prepare();
    await core.#handoffs.prepare();
    await core.#targets.prepare();
    await core.#targets.a2a(); // It warns of tokens.
    return core;
  }

  private constructor(parts: CoreParts) {
    const home = parts.home ?? homedir();
    this.#parts = parts;
    this.#clock = parts.clock ?? systemClock;
    this.#say = parts.say ?? sayOnStderr;
    this.#logs = new Logs(parts.folder);
    this.#targets = new Targets(parts.folder, home, this.#say);
    this.#handoffs = new Handoffs(parts.folder);
    const programs = parts.programs ?? { claude: join(home, ".claude"), codex: join(home, ".codex") };
    const own = { logs: this.#logs, targets: this.#targets, handoffs: this.#handoffs };
    this.#transcripts = new Transcripts({ ...own, programs, clock: this.#clock });
    this.#island = new Island(home);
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
      this.#begun.resolve(store);
    } catch (error) {
      this.#begun.reject(error);
      await store?.end(); // Else it would go on trying, and the program would not end.
      throw error;
    }
  }

  /** The end is near: whoever still waits for begin() is told so, and no more old sessions go. */
  giveUp(): void {
    this.#cleanUp?.end();
    this.#begun.resolve(null);
  }

  /** Writes what is not on the disk yet. Call it when no answer is under way any more. */
  async end(): Promise<void> {
    this.giveUp();
    const store = await this.#begun.promise.catch(() => null); // begin() has told its caller why.
    await store?.end();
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
    return this.#with(caller, async (store) => listOf({ sessions: rowsOf(store) }));
  }

  /** The sessions that need something from the user. */
  pending(caller: Caller): Promise<Answer> {
    return this.#with(caller, async (store) => {
      return listOf({ sessions: rowsOf(store).filter((row) => needsSomething(row["attention"])) });
    });
  }

  show(caller: Caller, { sid: given, limit, offset, extract }: ShowQuestion): Promise<Answer> {
    return this.#about(caller, given, async (store, sid) => {
      if (extract !== "" && extract !== "result") return refusal(400, "extract must be result");
      const entry = sid === null ? undefined : store.get(sid);
      if (sid === null || entry === undefined) return extract ? this.#island.conclusion() : this.#island.show();
      const isRunning = store.isRunning(sid);
      if (extract) return conclusionAnswer(sid, entry, this.#logs, isRunning);
      return showAnswer(sid, entry, this.#logs, isRunning, limit, offset);
    });
  }

  archive(caller: Caller, sid: string): Promise<Answer> {
    return this.#about(caller, sid, async (store, found) => {
      if (found === null) return this.#island.command();
      const parts = { store, logs: this.#logs, targets: this.#targets, queue: this.#queue };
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
      return this.#about(caller, question.sid, async (store, sid, asked) => {
        const entry = sid === null ? undefined : store.get(sid);
        const elsewhere = asked.includes("/") ? "on other machines" : "of Vibe Island";
        if (sid === null || entry === undefined) return cannotReadYet(elsewhere);
        // The clean-up is deleting its log, and would not see a new file.
        if (isTruthy(entry.get("removed"))) return refusal(404, "sid not found");
        return this.#transcripts.ofSession(sid, entry, store.isRunning(sid));
      });
    });
  }

  /** Only sessions of Vibe Island have that. Which of the two it is counts when there is a bridge. */
  resume(caller: Caller, _command: "resume" | "restart", sid: string): Promise<Answer> {
    return this.#about(caller, sid, async (store, _full, asked) => {
      const kind = kindOfSid(store, asked);
      return kind === null ? this.#island.command() : refusal(400, `${kind} session cannot resume or restart`);
    });
  }

  /** For everything else that only Vibe Island has. The question counts when there is a bridge. */
  island(caller: Caller, _question: IslandQuestion): Promise<Answer> {
    return this.#with(caller, async () => this.#island.command());
  }

  async #with(caller: Caller, work: (store: Store) => Promise<Answer>): Promise<Answer> {
    if (caller.may !== "all") return refusal(403, "not allowed");
    const store = await this.#begun.promise;
    return store === null ? refusal(503, "paihuo is stopping") : work(store);
  }

  /** Finds the session of a sid. `work` gets null if only Vibe Island may know it, and what was asked for. */
  #about(
    caller: Caller,
    given: string,
    work: (store: Store, sid: string | null, asked: string) => Promise<Answer>,
  ): Promise<Answer> {
    return this.#with(caller, async (store) => {
      const asked = strip(given);
      if (asked === "") return refusal(400, "sid required");
      return nodeProblem(store, asked) ?? sidProblem(store, asked) ?? (await work(store, sidOf(store, asked), asked));
    });
  }
}

function listOf(lists: { readonly [name: string]: readonly Row[] }): Answer {
  return { status: 200, body: { exit_code: 0, stdout: writeJson(lists), stderr: "", island: ISLAND } };
}

function rowsOf(store: Store): Row[] {
  const ours = store.entries().filter(([, entry]) => isListed(entry));
  // The registry is in starting order, and its times have whole seconds only.
  return newestFirst(ours.toReversed().map(([sid, entry]) => rowOf(sid, entry)));
}

function isListed(entry: Entry): boolean {
  return kindOf(entry) !== null && !isTruthy(entry.get("archived"));
}

/** No node can be asked yet, so each of them is like one that is not in nodes.json any more. */
function nodeProblem(store: Store, sid: string): Answer | null {
  if (!sid.includes("/")) return null;
  const isThere = store.entries().some(([key, entry]) => isOnNode(entry) && key.startsWith(sid));
  return isThere ? refusal(410, "node is gone") : null;
}
