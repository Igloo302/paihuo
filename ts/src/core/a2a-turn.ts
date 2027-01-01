/**
 * One turn of a conversation with an A2A agent: a message, and its task until that is over.
 *
 * The agent may answer at once, or only when it has finished, or never. Whatever it does, the turn
 * gets one end: from its answer, from the time limit, or from whoever stops it. That one has the
 * last word, but first the agent is asked to stop, too.
 */

import { endForAll, spentSeconds, within } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { describeError, errorCode, systemWords, traceOf } from "../os/errors.ts";
import { LimitedLog, NotAFileError } from "../os/files.ts";
import { Float } from "../os/json.ts";
import type { JsonObject } from "../os/json.ts";
import { firstCharacters, resultOf } from "../os/text.ts";
import { A2aAgent, PACE, isError } from "./a2a-agent.ts";
import type { AgentParts, Pace } from "./a2a-agent.ts";
import { A2A_ENDS } from "./a2a-protocol.ts";
import { remoteField } from "./a2a-remote.ts";
import type { Remote } from "./a2a-remote.ts";
import { FIELD_MAX, failLine, failureOf, stateIn, wordsOf } from "./a2a-words.ts";
import { PREVIEW_MAX } from "./cli-words.ts";
import { STOPPED } from "./conclusion.ts";
import { withFields } from "./frozen.ts";
import type { Fields } from "./frozen.ts";
import type { Logs } from "./logs.ts";
import type { Places } from "./places.ts";
import { RemoteError } from "./remote.ts";
import type { Store } from "./store.ts";
import type { A2aTarget } from "./targets.ts";
import { STOP_MS } from "./turns.ts";

export const NOT_SURE = "[paihuo: the remote agent did not confirm that it stopped]";
/** So many questions for the state of a task may fail one after the other, before the next failure counts. */
const RETRIES = 5;

export interface TurnParts extends AgentParts {
  readonly store: Store;
  readonly logs: Logs;
  readonly clock: Clock;
  /** Who has one of the few places for turns like this. */
  readonly remotes: Places<A2aTurn>;
  readonly say: (line: string) => void;
}

export class A2aTurn {
  readonly sid: string;
  readonly #parts: TurnParts;
  readonly #pace: Pace;
  /** Ends every question that is under way. */
  readonly #hangUp = endForAll();
  /** Settles when the agent has said which task it is. */
  readonly #known = Promise.withResolvers<void>();
  /** Settles when all about it is over: its end is on the disk, or it has never begun. */
  readonly #over = Promise.withResolvers<void>();
  #agent: A2aAgent | null = null;
  /** The text of a question that this turn answers, as long as the agent may not have the answer. */
  #question: string | null = null;
  /** Seconds, and since when. */
  #limit = 0;
  #began = 0;
  #number = 0;
  /** Whether it reads the card of the agent. */
  #isMeeting = false;
  #hasBegun = false;
  #hasEnded = false;
  /** Whether the agent has said that nothing runs any more. */
  #isOver = false;
  /** What the log has; null as long as nothing could be written. */
  #text: string | null = null;
  #pause: number;
  /** What the turn has come to because somebody has stopped it. That counts more than all else. */
  #stopped: Fields | null = null;
  #stopping: Promise<void> | null = null;

  constructor(parts: TurnParts, sid: string) {
    this.sid = sid;
    this.#parts = parts;
    this.#pace = parts.pace ?? PACE;
    this.#pause = this.#pace.pollMs;
  }

  /** Finds out how to talk to the agent, for a new conversation. RemoteError if that is not possible. */
  async meet(target: A2aTarget): Promise<Remote> {
    if (this.#stopped !== null) throw new RemoteError("stopped");
    this.#isMeeting = true;
    this.#agent = await A2aAgent.meet(this.#parts, target, this.#hangUp.signal);
    this.#isMeeting = false;
    return this.#agent.remote;
  }

  /** The same for one that goes on. With a `question`, the text is the answer to that. */
  async goOn(target: A2aTarget, remote: Remote, question: string | null): Promise<void> {
    this.#agent = await A2aAgent.again(this.#parts, target, remote, this.#hangUp.signal);
    this.#question = question;
  }

  /** Runs the turn. It has to be recorded already, and nobody has heard of it. `limit` is in seconds. */
  begin(text: string, limit: number): void {
    const { store, clock } = this.#parts;
    this.#hasBegun = true;
    this.#limit = limit;
    this.#began = clock.now();
    this.#number = store.turnOf(this.sid);
    if (this.#mine().remote.task !== "") this.#known.resolve();
    try {
      this.#write(""); // What the last turn has left is gone before anybody hears of this one.
    } catch {
      // The next write fails as well, and then the turn does.
    }
    void this.#run(text);
  }

  /** It has come to nothing: its place is free again, without a word about it in the entry. */
  giveUp(): void {
    if (this.#hasBegun || this.#hasEnded) return;
    this.#hasEnded = true;
    this.#parts.remotes.free(this);
    this.#over.resolve();
  }

  /** Ends it: as failed for a `reason`, or as stopped without one. Settles when that is recorded. Twice is like once. */
  stop(reason: string): Promise<void> {
    return (this.#stopping ??= this.#stop(reason));
  }

  async #stop(reason: string): Promise<void> {
    const { clock } = this.#parts;
    this.#stopped = reason === "" ? { activity: "done", result: STOPPED } : { activity: "failed", result: failLine(reason) };
    if (!this.#hasBegun) {
      if (this.#isMeeting) this.#hangUp.abort(); // Nobody has had a message yet.
      return void (await within(clock, STOP_MS, this.#over.promise));
    }
    // The answer to the message may be on its way, with the id of the task.
    await within(clock, this.#pace.settleMs, Promise.race([this.#known.promise, this.#over.promise]));
    const isSure = this.#hasEnded || (await this.#cancel());
    await within(clock, STOP_MS, this.#finish({}, isSure)); // Not for ever, if the disk hangs.
  }

  /** The whole turn. It never fails: whatever happens, the turn gets an end. */
  async #run(text: string): Promise<void> {
    const agent = this.#mine();
    try {
      // Then no message goes out any more. But a task may wait for an answer.
      if (this.#stopped !== null) return await this.#finish({}, this.#question === null || (await this.#cancel()));
      let answer = await agent.say(text, () => (this.#stopped === null ? this.#left() : 0));
      this.#question = null;
      while (!(await this.#take(answer))) answer = await this.#nextAnswer();
    } catch (error) {
      await this.#fail(error).catch((other: unknown) => {
        this.#parts.say(agent.clean(traceOf(other)));
        return this.#finish({ activity: "failed", result: "FAIL internal error" }, false);
      });
    }
  }

  #mine(): A2aAgent {
    if (this.#agent === null) throw new Error("a turn without an agent");
    return this.#agent;
  }

  /** The milliseconds until its time limit. */
  #left(): number {
    return this.#began + this.#limit * 1000 - this.#parts.clock.now();
  }

  /** Asks for the task again, after a pause that grows every time. */
  async #nextAnswer(): Promise<JsonObject> {
    let [retries, patience] = [RETRIES, this.#pace.callMs];
    for (;;) {
      const pause = Math.max(0, Math.min(this.#pause, this.#left()));
      this.#pause = Math.min(this.#pause * 1.5, this.#pace.pollMaxMs);
      await within(this.#parts.clock, pause, this.#over.promise);
      try {
        return await this.#mine().look(Math.min(patience, this.#left()));
      } catch (error) {
        if (!(error instanceof RemoteError)) throw error;
        if (isError(error, "TASK_NOT_FOUND")) throw new RemoteError("the remote agent no longer knows the task");
        // If it is late, it may be busy with this very task, so only the time limit of the turn
        // counts. Tries that wait longer and longer do not pile up there.
        if (error.how === "late") patience *= 2;
        else if (!error.again || retries === 0) throw error;
        else retries -= 1;
      }
    }
  }

  /** Takes what the agent says. False if it is still working. */
  async #take(answer: JsonObject): Promise<boolean> {
    const { store } = this.#parts;
    const agent = this.#mine();
    const state = stateIn(answer);
    const hasNews = agent.keep(answer, state === "input_required");
    this.#isOver = A2A_ENDS.includes(state);
    if (agent.remote.task !== "") this.#known.resolve();
    const { note, output, text: all } = wordsOf(answer, state);
    const text = agent.clean(all);
    const result = state === "completed" ? resultOf(text) : null;
    // A conclusion counts also if its log cannot be written. Without one, the log is all that there is of the answer.
    const isKept = this.#isOver && (state !== "completed" || result !== null);
    if (!isKept && text !== this.#text && !this.#hasEnded) this.#write(text);
    if (state === "submitted" || state === "working") {
      if (!hasNews || this.#hasEnded) return this.#hasEnded;
      store.change(this.sid, "progress", { remote: remoteField(agent.remote, store.get(this.sid)) }, this.#number);
      await store.saved(); // After a crash, the conversation goes on under the name that the agent has given it.
      return false;
    }
    if (this.#stopped !== null && !this.#isOver) return true; // stop() goes on: it cancels the task.
    const preview = text === "" ? {} : { preview: firstCharacters(text, PREVIEW_MAX) };
    if (state === "completed") {
      await this.#finish({ ...preview, activity: "waiting_for_input", result: result && firstCharacters(result, FIELD_MAX) }, true, text);
    } else if (state === "input_required") {
      await this.#finish({ ...preview, activity: "waiting_for_input", result: null, attention: "input-required" });
    } else {
      const isSure = state !== "auth_required" || (await this.#cancel());
      await this.#finish({ ...preview, activity: "failed", result: failureOf(state, agent.clean(note), agent.clean(output)) }, isSure, text);
    }
    return true;
  }

  /** For whatever goes wrong during the turn. */
  async #fail(error: unknown): Promise<void> {
    const isRemote = error instanceof RemoteError;
    if (isRemote && error.how !== "refused") this.#question = null;
    if (this.#hasEnded || this.#stopped !== null) return; // stop() goes on: it cancels the task.
    if (isRemote && this.#left() > 0) return this.#failed(error.message, true);
    // An agent that still waits for its answer has nothing to cancel.
    if (isRemote) return this.#failed(`timeout after ${this.#limit}s`, this.#question !== null || (await this.#cancel()));
    const isDisk = errorCode(error) !== "" || error instanceof NotAFileError;
    if (isDisk) return this.#failed(`paihuo cannot write: ${systemWords(error)}`, await this.#cancel());
    this.#parts.say(this.#mine().clean(traceOf(error)));
    return this.#failed("internal error", true);
  }

  #failed(reason: string, isSure: boolean): Promise<void> {
    const agent = this.#mine();
    const fields = { activity: "failed", result: failLine(agent.clean(reason)) };
    if (this.#question === null) return this.#finish(fields, isSure);
    // The agent did not take the answer, so it can be given again.
    const open = { attention: "input-required", remote: remoteField({ ...agent.remote, open: true }, this.#parts.store.get(this.sid)) };
    return this.#finish({ ...fields, ...open }, isSure, this.#question);
  }

  /** Asks the agent to stop. True if nothing runs there any more. It never fails, for then the turn would have no end. */
  async #cancel(): Promise<boolean> {
    const agent = this.#mine();
    if (this.#isOver) return true;
    return agent.cancel(() => this.#isOver).catch((error: unknown) => {
      this.#parts.say(agent.clean(traceOf(error))); // It is a mistake of ours.
      return false;
    });
  }

  /** Records the end, once. `text` is what the log has to say then. */
  async #finish(fields: Fields, isSure = true, text = this.#text): Promise<void> {
    if (this.#hasEnded) return this.#over.promise;
    this.#hasEnded = true;
    const { store, remotes } = this.#parts;
    const spent = new Float(spentSeconds(store.spent(this.sid) ?? 0));
    const remote = remoteField(this.#mine().remote, store.get(this.sid));
    const ends = this.#stopped === null ? { remote, ...fields } : { remote: withFields(remote, { open: false }), ...this.#stopped };
    await this.#endLog(text, isSure);
    store.change(this.sid, "end", { attention: "", settled: true, duration_sec: spent, process_exit_code: null, ...ends }, this.#number);
    remotes.free(this);
    this.#hangUp.abort();
    await store.saved().catch(() => undefined); // The writer has told why, and tries again.
    this.#over.resolve();
  }

  /** An error is that of the disk. */
  #write(text: string): void {
    const log = new LimitedLog(this.#parts.logs.output(this.sid));
    log.begin();
    log.append(text);
    this.#text = text;
  }

  /** Leaves `text` in the log, and a last line if the agent may still work. */
  async #endLog(text: string | null, isSure: boolean): Promise<void> {
    const { logs, say } = this.#parts;
    try {
      if (text !== null && text !== this.#text) this.#write(text);
      if (!isSure) await logs.addLastLine(this.sid, NOT_SURE);
    } catch (error) {
      say(`cannot write a log: ${describeError(error)}`);
    }
  }
}
