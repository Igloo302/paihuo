/**
 * An open session with an agent that stays between its turns: one process, from its start to its
 * end.
 *
 * It has a place from the first moment on, and gives it back when its agent has ended: whoever gets
 * the place may need the same app. What becomes of a turn is in the Store before anybody is told,
 * and only the turn itself writes it down, also if somebody else has ended it.
 */

import { within } from "../os/clock.ts";
import { describeError, traceOf } from "../os/errors.ts";
import { LimitedLog } from "../os/files.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { firstCharacters } from "../os/text.ts";
import type { AcpAgent } from "./acp-agent.ts";
import { endIfWaiting, SessionWaiting } from "./acp-waiting.ts";
import { isOnce } from "./acp-jobs.ts";
import type { Job, SessionTarget } from "./acp-jobs.ts";
import { START_MS, filesFor, openAgain, openNew, placeFor, startAgent } from "./acp-opening.ts";
import type { OpeningParts } from "./acp-opening.ts";
import { SaidText, listenAnew } from "./acp-said.ts";
import type { Fault } from "./acp-said.ts";
import { askForTurn, cancelTurn, endOf, recordOf } from "./acp-turn.ts";
import type { TurnEnd, TurnParts } from "./acp-turn.ts";
import type { Way } from "./acp-words.ts";
import { WORDS_MAX } from "./answer.ts";
import { STOPPED } from "./conclusion.ts";
import type { Fields } from "./frozen.ts";
import { afterMistake, withInbound } from "./inbound.ts";
import type { Places } from "./places.ts";
import { STOP_MS } from "./turns.ts";

const IDLE_MS = 900_000;

export interface SessionParts extends OpeningParts, TurnParts {
  readonly places: Places<AcpSession>;
}

export interface SessionOptions {
  /** Whether it gives way when somebody needs its place, because nobody will end it: it is of a batch, or of an A2A client. */
  readonly givesWay: boolean;
  /** How many processes the session had before this one. */
  readonly earlier?: number;
}

/** "opening": no turn has begun. "ending" is told only to who wants a turn: it takes none any more. */
type Stage = "opening" | "idle" | "working";

export class AcpSession {
  readonly sid: string;
  /** Settles when its agent has ended and its place is free. */
  readonly gone: Promise<void>;
  readonly #parts: SessionParts;
  readonly #options: SessionOptions;
  readonly #left = Promise.withResolvers<void>();
  #job: Job | null = null;
  #agent: AcpAgent | null = null;
  #ways: readonly Way[] = [];
  /** The id that the agent has given its conversation. */
  #conversation = "";
  /** Null as long as nothing that the agent says belongs to a turn of ours. */
  #said: SaidText | null = null;
  /** The answer that ends the turn. */
  #answer: Promise<JsonValue> | null = null;
  #told: Fields = {};
  #stage: Stage = "opening";
  #isClosed = false;
  /** What the turn has come to because somebody has stopped it. That counts more than all else. */
  #stopped: Fields | null = null;
  #cancelling: Promise<void> | null = null;
  #retiring: Promise<void> | null = null;
  #callOffIdle = (): void => undefined;
  readonly #waiting = new SessionWaiting();

  constructor(parts: SessionParts, sid: string, options: SessionOptions) {
    this.sid = sid;
    this.#parts = parts;
    this.#options = options;
    this.gone = this.#left.promise;
  }

  get target(): SessionTarget | null { return this.#job?.target ?? null; }
  get isClosed(): boolean { return this.#isClosed; }
  get comesBack(): boolean { return this.#ways.length > 0; }
  get heardAt(): number { return this.#agent?.heardAt ?? 0; }

  /** For the entry: the Python version tells by it whether a change comes from an earlier process. */
  get count(): Fields {
    return this.comesBack ? { reopened: this.#options.earlier ?? 0 } : {};
  }

  /** Starts the agent and lets it begin a conversation. Returns the id of that. */
  async open(job: Job): Promise<string> {
    const { logs } = this.#parts;
    this.#said = new SaidText(new LimitedLog(logs.output(this.sid)), filesFor(this.#parts, this.sid, job)); // Words before the first prompt belong to its turn.
    this.#conversation = await openNew(await this.#begin(job), placeFor(job, logs.files(this.sid)));
    this.#mustBeOpen();
    return this.#conversation;
  }

  /** The same for an old one, until `end` by the clock at most. */
  async reopen(job: Job, conversation: string, end: number): Promise<void> {
    const agent = await this.#begin(job);
    const { clock, logs } = this.#parts;
    await openAgain(agent, this.#ways, clock, placeFor(job, logs.files(this.sid)), { conversation, end });
    this.#conversation = conversation;
    this.#mustBeOpen();
  }

  /** Somebody may have ended it while the agent did its part, and then it has no turn. Whoever has started it gives it up. */
  #mustBeOpen(): void {
    if (this.#isClosed) throw new Error("session was stopped while it was opened");
  }

  async #begin(job: Job): Promise<AcpAgent> {
    this.#job = job;
    const { permission } = job.target;
    const host = {
      hear: (update: JsonObject) => {
        this.#waiting.hear(update, job, this.#parts.store, this.sid);
        return this.#said?.hear(update);
      },
      flush: () => this.#said?.flush(),
      permission: () => (this.#said === null ? null : permission),
    };
    const agent = await startAgent(this.#parts, this.sid, job, host, () => this.#isClosed);
    this.#agent = agent;
    this.#mustBeOpen();
    void agent.gone.then(() => (this.#stage === "idle" ? this.retire("expire") : undefined)); // A turn notices by itself.
    const ways = await agent.introduce(START_MS);
    if (!isOnce(job)) this.#ways = ways;
    return agent;
  }

  /** The words for an error, as long as its agent is there. */
  async describe(error: unknown): Promise<string> {
    return firstCharacters(await (this.#agent?.describe(error) ?? describeError(error)), WORDS_MAX);
  }

  /**
   * Takes it for a turn, from which moment on nobody else gets one. "busy": another turn runs, or
   * its agent is being started. "ending": it takes no turn any more, and `gone` tells when it is over.
   */
  claim(): "mine" | "busy" | "ending" {
    if (this.#stage !== "idle") return this.#isClosed ? "ending" : "busy";
    if (this.#isClosed || (this.#agent?.hasExited ?? true) || !this.#parts.places.keep(this)) return "ending";
    this.work();
    return "mine";
  }

  /** The same for one that was just opened. */
  work(): void {
    this.#callOffIdle();
    this.#stage = "working";
  }

  /** The turn that it was taken for could not begin, or is over: it waits for the next one. */
  rest(isSpare: boolean): void {
    const { places } = this.#parts;
    this.#stage = "idle";
    if (this.#isClosed || (this.#agent?.isGone ?? true)) return void this.retire("expire");
    this.#endWhenIdle(this.#parts.clock.now(), IDLE_MS);
    // To go on with it later costs a moment. All others would lose their memory.
    if (isSpare || this.comesBack || this.#options.givesWay) {
      places.offer(this, { comesBack: this.comesBack, end: () => this.retire("expire") });
    }
  }

  #endWhenIdle(since: number, ms: number): void {
    const { clock } = this.#parts;
    this.#callOffIdle = clock.after(ms, () => {
      const left = Math.max(since, this.heardAt) + IDLE_MS - clock.now();
      if (left > 0) this.#endWhenIdle(since, left);
      else void this.retire("expire");
    });
  }

  /** Runs a turn that is recorded already. Its first one goes on with what the agent has said so far. */
  run(text: string, isFirst = false, told: Fields = {}): void {
    this.#waiting.bind(this.#parts.store.turnOf(this.sid));
    this.#told = told;
    const old = isFirst ? this.#said : null;
    const { said, fault } = old === null ? listenAnew(this.#parts.logs.output(this.sid), filesFor(this.#parts, this.sid, this.#job)) : { said: old, fault: null };
    void this.#turn(text, said, fault);
  }

  /** The whole turn. It never fails: whatever happens, the turn gets an end. */
  async #turn(text: string, said: SaidText, fault: Fault | null): Promise<void> {
    const { store, logs, clock, say } = this.#parts;
    const number = store.turnOf(this.sid);
    try {
      const asked = fault === null ? this.#ask(text, said) : Promise.reject(fault.error);
      const answer = asked.finally(() => store.stopClock(this.sid)); // What comes after that is not its time.
      await this.#finish(endIfWaiting(store, this.sid, await endOf(logs, this.sid, said, answer, (error) => this.describe(error))), said, number);
      const problem = said.release(); // Late words change nothing any more.
      if (problem !== null) say(`cannot write a log: ${describeError(problem.error)}`);
    } catch (error) {
      say(traceOf(error));
      store.change(this.sid, "end", afterMistake(store.get(this.sid), clock), number);
      await this.giveUp();
    }
  }

  /** Records what the turn has come to. Without its agent, the session is over too. */
  async #finish({ fields, isLost }: TurnEnd, said: SaidText, number: number): Promise<void> {
    const { store } = this.#parts;
    this.#isClosed ||= isLost || isOnce(this.#job);
    // It is over anyway, and only its agent still has to go. A stop that comes meanwhile changes nothing.
    if (isOnce(this.#job) && !isLost) this.#stopped ??= { ...fields, activity: fields["activity"] === "failed" ? "failed" : "done", expired: true };
    if (isLost) await this.#cancel();
    let [stopped, news]: [Fields | null, Fields] = [null, {}];
    do {
      stopped = this.#stopped;
      if (this.#isClosed) await this.#agent?.kill();
      const more = { process_exit_code: this.#agent?.exit ?? null, ...this.count };
      news = await recordOf(this.#parts, this.sid, stopped ?? fields, more, said.files);
    } while (stopped !== this.#stopped); // Somebody has stopped it just now.
    store.change(this.sid, "end", news, number);
    void store.recordWithout(this.sid, "end", ["waiting"]);
    this.#waiting.reset();
    if (this.#isClosed) this.#leave();
    else this.rest(news["activity"] === "failed");
  }

  async #ask(text: string, said: SaidText): Promise<JsonValue> {
    const [agent, job] = [this.#agent, this.#job];
    if (agent === null || job === null || this.#isClosed) throw new Error("session was stopped before its turn");
    this.#said = said;
    const prompt = { conversation: this.#conversation, text, timeout: job.target.timeout, told: this.#told };
    const { answer, result } = askForTurn(agent, this.#parts.clock, said, prompt);
    this.#answer = answer;
    return result;
  }

  /** Asks the agent to end the turn, and gives it a moment for that. Twice is like once. */
  #cancel(): Promise<void> {
    const agent = this.#agent;
    if (agent === null) return Promise.resolve();
    return (this.#cancelling ??= cancelTurn(agent, this.#parts.clock, this.#conversation, this.#answer));
  }

  /**
   * Ends it, and with it the turn that runs: as failed for a `reason`, or as stopped without one.
   * Settles when its agent has ended and that is recorded. If no turn has begun yet, none does, and
   * the entry stays as the last one has left it.
   */
  async stop(reason: string): Promise<void> {
    const { clock, store } = this.#parts;
    if (this.#stage === "idle") await this.retire("stop");
    else {
      this.#isClosed = true;
      if (this.#stage === "working") {
        const ends = reason === "" ? { activity: "done", result: STOPPED } : { activity: "failed", result: `FAIL ${reason}` };
        this.#stopped ??= { ...ends, expired: true };
        await this.#cancel();
      }
      await this.#agent?.kill();
      await within(clock, STOP_MS, this.gone);
    }
    await within(clock, STOP_MS, store.saved().catch(() => undefined)); // The writer has told why, and tries again.
  }

  /** Ends an idle session: it is over, and its last turn stays as it was. Twice is like once. */
  retire(why: "stop" | "expire"): Promise<void> {
    const [first, idle] = [this.#retiring === null, this.#stage === "idle"];
    this.#isClosed = true;
    const done = (this.#retiring ??= this.#retire(why).catch((error: unknown) => this.#parts.say(traceOf(error))).finally(() => this.#leave()));
    if (first && idle) this.#parts.places.offer(this, { comesBack: this.comesBack, end: () => done });
    return done;
  }

  async #retire(why: "stop" | "expire"): Promise<void> {
    const { store, logs, clock } = this.#parts;
    this.#callOffIdle();
    const agent = this.#agent;
    if (agent?.isGone) await agent.untilExit(); // For its exit code.
    await agent?.kill();
    const entry = store.get(this.sid);
    const activity = entry?.get("activity") === "failed" ? {} : { activity: "done" };
    const fields = { process_exit_code: agent?.exit ?? null, ...this.count, expired: true, ...activity };
    store.change(this.sid, why, await withInbound(this.sid, entry, fields, logs, clock));
  }

  /** It has come to nothing: ends the agent, without a word about it in the entry. */
  async giveUp(): Promise<void> {
    this.#isClosed = true;
    await this.#agent?.kill();
    this.#leave();
  }

  /** The next process may have the log now, so nothing of this one gets into it. */
  #leave(): void {
    this.#said = null;
    this.#callOffIdle();
    this.#parts.places.free(this);
    this.#left.resolve();
  }
}
