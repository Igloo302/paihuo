/**
 * What paihuo does, for whoever asks: HTTP, MCP and A2A today, later an inbox.
 *
 * Nothing here knows how a request gets in. Tasks go to acp:, cli: and a2a: targets and plugins.
 */

import { join } from "node:path";

import { endForAll, within } from "../os/clock.ts";
import type { JsonObject } from "../os/json.ts";
import { strip } from "../os/text.ts";
import { A2aError } from "./a2a-protocol.ts";
import { refusal } from "./answer.ts";
import type { Answer, Caller } from "./answer.ts";
import { archive } from "./archive.ts";
import { startBatch, waitForBatch } from "./batches.ts";
import type { BatchQuestion } from "./batches.ts";
import { CleanUp } from "./cleanup.ts";
import type { ClientTasks } from "./client-tasks.ts";
import { openedFor, toolsFor } from "./core-parts.ts";
import type { CoreParts, Opened, Tools } from "./core-parts.ts";
import { listOf } from "./island.ts";
import type { IslandQuestion } from "./island.ts";
import { endAllIn } from "./places.ts";
import { rowsOfPlugins, statesOf } from "./plugins.ts";
import { entryNow, needsSomething, nodeProblem, rowsOf, sessionOf, sidOf, sidProblem } from "./session.ts";
import { settleSessions } from "./settle.ts";
import { conclusionAnswer, showAnswer } from "./show.ts";
import type { ShowQuestion } from "./show.ts";
import { Store } from "./store.ts";
import { sendText, startTask, stopSession } from "./tasks.ts";
import type { StartQuestion } from "./tasks.ts";
import { transcriptQuestion } from "./transcript.ts";
import { STOP_MS } from "./turns.ts";
import { onceSaved, wait } from "./wait.ts";
import type { WaitQuestion } from "./wait.ts";

export { A2A_CODES, A2A_STATES, A2aError, envelope, isA2aVersion, textParts, wrongField } from "./a2a-protocol.ts";
export type { Answer, Caller } from "./answer.ts";
export type { BatchQuestion } from "./batches.ts";
export type { ClientTask, TaskPlace } from "./client-tasks.ts";
export { ISLAND } from "./island.ts";
export type { IslandQuestion } from "./island.ts";
export type { Programs } from "./conversations.ts";
export type { CoreParts } from "./core-parts.ts";
export type { ShowQuestion } from "./show.ts";
export type { StartQuestion } from "./tasks.ts";
export { SIDS_MAX, WAIT_MAX_SEC } from "./wait.ts";
export type { WaitQuestion } from "./wait.ts";

const STOPPED = "paihuo stopped";
const STOPPING = "paihuo is stopping";

export class Core {
  readonly #parts: CoreParts;
  readonly #tools: Tools;
  /** Null if paihuo ends before it is there. */
  readonly #begun = Promise.withResolvers<Opened | null>();
  /** paihuo ends, and with it all waits. */
  readonly #ending = endForAll();
  #cleanUp: CleanUp | null = null;

  /** Makes the files that are missing. It does not touch the sessions: the port may be taken. */
  static async prepare(parts: CoreParts): Promise<Core> {
    const core = new Core(parts);
    const { logs, handoffs, targets, plugins } = core.#tools;
    await logs.prepare();
    await handoffs.prepare();
    await targets.prepare();
    await targets.a2a(); // It warns of tokens.
    await targets.tokenNames(); // From now on they are known, whatever becomes of the files.
    await plugins.prepare(); // It tells of mistakes in the list.
    return core;
  }

  private constructor(parts: CoreParts) {
    this.#parts = parts;
    this.#tools = toolsFor(parts);
    this.#begun.promise.catch(() => undefined); // begin() tells it to its caller.
  }

  /**
   * Reads the sessions, settles what a stop or a crash has left, and removes old ones. Questions
   * that come earlier wait for that. If it fails, paihuo must not go on.
   */
  async begin(): Promise<void> {
    const { folder, keepDays } = this.#parts;
    const { logs, clock, say } = this.#tools;
    let store: Store | null = null;
    try {
      store = await Store.open(join(folder, "registry.json"), this.#parts);
      await settleSessions(store, logs, clock, say);
      await store.saved();
      this.#cleanUp = new CleanUp({ ...this.#tools, store, keepDays });
      await this.#cleanUp.begin();
      this.#begun.resolve(openedFor(this.#tools, store, this.#ending.signal));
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
    const { batches, turns, places, remotes, agents, clock } = this.#tools;
    this.#cleanUp?.end();
    const areOver = batches.end(STOPPED); // First: they must not begin a task in a place that gets free.
    await Promise.all([turns.endAll(STOPPED), endAllIn(places, STOPPED), endAllIn(remotes, STOPPED)]);
    await agents.endAll(); // None should be left. If one is, it must not outlive us.
    await within(clock, STOP_MS, areOver);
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
  async counts(): Promise<Readonly<Record<"acp" | "cli" | "a2a" | "plugins", number>>> {
    const { targets, plugins } = this.#tools;
    const [counts, count] = await Promise.all([targets.counts(), plugins.count()]);
    return { ...counts, plugins: count };
  }

  /**
   * The `acp:` or `cli:` target of this machine with this id, or null. It needs no key either:
   * whoever asks for the card of an agent knows its name.
   */
  async agent(id: string): Promise<{ readonly remembers: boolean } | null> {
    const target = await this.#tools.targets.agent(id);
    return target === undefined ? null : { remembers: !("conversation" in target) || target.conversation !== null };
  }

  /** The tasks that A2A clients have given to these. An A2aError if there is no answer for this caller. */
  async clientTasks(caller: Caller): Promise<ClientTasks> {
    if (caller.may !== "all") throw new A2aError("INVALID_REQUEST", "not allowed");
    const opened = await this.#begun.promise;
    if (opened === null) throw new A2aError("INTERNAL_ERROR", STOPPING);
    return opened.clientTasks;
  }

  targets(caller: Caller): Promise<Answer> {
    return this.#with(caller, async () => {
      const { targets, plugins } = this.#tools;
      const [rows, listed] = await Promise.all([targets.rows(), plugins.prepare()]);
      const { status, body } = listOf({ folders: [], targets: [...rows, ...rowsOfPlugins(listed)] });
      return { status, body: listed.length === 0 ? body : { ...body, plugins: statesOf(listed) } };
    });
  }

  sessions(caller: Caller): Promise<Answer> {
    return this.#with(caller, ({ store }) => onceSaved(store, listOf({ sessions: rowsOf(store) })));
  }

  /** The sessions that need something from the user. */
  pending(caller: Caller): Promise<Answer> {
    return this.#with(caller, ({ store }) => {
      return onceSaved(store, listOf({ sessions: rowsOf(store).filter((row) => needsSomething(row["attention"])) }));
    });
  }

  show(caller: Caller, { sid: given, limit, offset, extract }: ShowQuestion): Promise<Answer> {
    return this.#about(caller, given, async ({ store }, sid) => {
      if (extract !== "" && extract !== "result") return refusal(400, "extract must be result");
      const entry = sid === null ? undefined : entryNow(store, sid);
      if (sid === null || entry === undefined) return extract ? this.#tools.island.conclusion() : this.#tools.island.show();
      const isRunning = store.isRunning(sid);
      if (extract) return onceSaved(store, conclusionAnswer(sid, entry, this.#tools.logs, isRunning));
      return onceSaved(store, showAnswer(sid, entry, this.#tools.logs, isRunning, limit, offset));
    });
  }

  /**
   * Hands out a task. It answers as soon as the session is on the disk, and the task goes on if
   * nobody waits for that any more.
   */
  start(caller: Caller, question: StartQuestion): Promise<Answer> {
    return this.#with(caller, (opened) => startTask(this.#partsFrom(opened), question));
  }

  /** The same for several tasks. It may also wait for the end of all. */
  startBatch(caller: Caller, question: BatchQuestion): Promise<Answer> {
    return this.#with(caller, (opened) => startBatch(this.#partsFrom(opened), caller, question));
  }

  /** The next message in a session. */
  send(caller: Caller, { sid, text }: { readonly sid: string; readonly text: string }): Promise<Answer> {
    return this.#with(caller, async (opened) => {
      return nodeProblem(opened.store, strip(sid)) ?? (await sendText(this.#partsFrom(opened), strip(sid), text));
    });
  }

  /** Ends the turn of a session, with everything that its agent has started. */
  stop(caller: Caller, sid: string): Promise<Answer> {
    return this.#with(caller, async (opened) => {
      return nodeProblem(opened.store, strip(sid)) ?? (await stopSession(this.#partsFrom(opened), strip(sid)));
    });
  }

  /** Answers when the turns are over or the time is up. Fails with the reason of `caller.gone`. */
  wait(caller: Caller, question: WaitQuestion): Promise<Answer> {
    return this.#with(caller, (opened) => {
      const parts = this.#partsFrom(opened);
      const batch = "run" in question ? this.#tools.batches.get(question.run) : undefined;
      return batch === undefined ? wait(parts, caller, question) : waitForBatch(parts, caller, batch, question);
    });
  }

  archive(caller: Caller, sid: string): Promise<Answer> {
    return this.#about(caller, sid, async (opened, found) => {
      return found === null ? this.#tools.island.command() : archive(this.#partsFrom(opened), found);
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
      if ("target" in question) return this.#tools.transcripts.ofNative(question.target, question.nativeId);
      return this.#about(caller, question.sid, ({ store }, sid, asked) => this.#tools.transcripts.ofSid(store, sid, asked));
    });
  }

  /** Only sessions of Vibe Island have that. Which of the two it is counts when there is a bridge. */
  resume(caller: Caller, _command: "resume" | "restart", sid: string): Promise<Answer> {
    return this.#about(caller, sid, async ({ store }, _full, asked) => {
      const found = sessionOf(store, asked);
      return found === null ? this.#tools.island.command() : refusal(400, `${found.kind} session cannot resume or restart`);
    });
  }

  /** For everything else that only Vibe Island has. The question counts when there is a bridge. */
  island(caller: Caller, _question: IslandQuestion): Promise<Answer> {
    return this.#with(caller, async () => this.#tools.island.command());
  }

  /** All that tasks, batches and waits need. */
  #partsFrom(opened: Opened) {
    return { ...this.#tools, ...opened, ending: this.#ending.signal };
  }

  async #with(caller: Caller, work: (opened: Opened) => Promise<Answer>): Promise<Answer> {
    if (caller.may !== "all") return refusal(403, "not allowed");
    const opened = await this.#begun.promise;
    return opened === null ? refusal(503, STOPPING) : work(opened);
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
