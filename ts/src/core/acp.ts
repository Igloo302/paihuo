/**
 * The sessions with acp: targets and plugins: agents that speak the Agent Client Protocol and stay
 * between their turns, so that /send goes on in the same process.
 *
 * An agent that says it can open an old conversation is started again for the next message when its
 * process has ended, whatever has ended it. All others lose their memory with it.
 */

import { caughtUp, sleep, utcStamp, within } from "../os/clock.ts";
import { asNumber, isTruthy, pythonStr, writeJson } from "../os/json.ts";
import { isLocked } from "../os/lock.ts";
import type { Queue } from "../os/queue.ts";
import { firstCharacters } from "../os/text.ts";
import { entryAgain, entryFor, groupOf, jobFor, sentOptions, targetFor, unusedBy } from "./acp-jobs.ts";
import type { AcpTask, Job, JobParts, SendOptions } from "./acp-jobs.ts";
import { LostError, REOPEN_MS, START_MS } from "./acp-opening.ts";
import { AcpSession } from "./acp-session.ts";
import type { SessionParts } from "./acp-session.ts";
import { refusal, withIgnored } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { DONE, RUNS_ON, STAYS } from "./cli.ts";
import { PREVIEW_MAX } from "./cli-words.ts";
import type { Entry, Fields } from "./frozen.ts";
import { inboundField, recordNextTurn, withInbound } from "./inbound.ts";
import type { Option } from "./manifest.ts";
import type { Line } from "./places.ts";
import { isKind } from "./session.ts";

/** So long a process that is about to end may keep the next one of its session waiting. */
const LEAVE_MS = 10_000;
const LOOK_MS = 200; // On Linux each look starts a program.
const [BUSY, GONE] = ["acp turn in progress", "acp session expired"];

export interface AcpParts extends SessionParts, JobParts {
  /** In which everything that needs a session for itself waits for its turn. */
  readonly queue: Queue;
}

export class Acp {
  readonly #parts: AcpParts;

  constructor(parts: AcpParts) {
    this.#parts = parts;
  }

  /**
   * A new session. It answers when the agent has opened it, or with the reason if it cannot. If
   * there is no place for it, it is refused, or with `line` waits there for one.
   */
  async start(task: AcpTask, line: Line | null = null): Promise<Answer> {
    const { places, logs, say } = this.#parts;
    const early = await jobFor(this.#parts, task); // What is wrong with it shows at once.
    if ("status" in early) return early;
    const session = new AcpSession(this.#parts, `acp-${crypto.randomUUID()}`, { givesWay: line !== null || task.inbound !== undefined });
    const full = await places.take(session, { line, group: groupOf(early.target) });
    if (full !== null) return full;
    let unused: readonly Option[];
    try {
      const job = line === null ? early : await jobFor(this.#parts, task); // It may not be so any more.
      if ("status" in job) {
        await session.giveUp();
        return job;
      }
      await this.#record(session, task, job, await session.open(job));
      unused = unusedBy(job.target);
    } catch (error) {
      const words = await session.describe(error);
      await session.giveUp(); // Only then its place is free: the next one may need the same app.
      const problem = await logs.removeFiles(session.sid);
      if (problem !== null) say(problem);
      return places.isClosed ? refusal(503, "paihuo is stopping") : failed("acp start failed", words);
    }
    session.run(task.text, true);
    const { sid } = session;
    const body = { ...DONE, stdout: writeJson({ sid }), sid };
    return withIgnored({ status: 200, body: task.run === null ? body : { ...body, run: task.run } }, task, unused);
  }

  async #record(session: AcpSession, { kind, name, text, run, inbound }: AcpTask, { target, folder }: Job, conversation: string): Promise<void> {
    const { store, queue, clock } = this.#parts;
    const entry = {
      ...{ target: `${kind}:${name}`, run, at: utcStamp(clock.date()), kind: "acp", folder },
      ...{ activity: "processing", result: "", preview: firstCharacters(text, PREVIEW_MAX), expired: false },
      ...{ ...entryFor(target), ...(inbound === undefined ? {} : { inbound: inboundField(inbound, clock) }) },
      ...(session.comesBack ? { session: conversation } : {}),
    };
    session.work();
    // In the queue too: somebody may see it in the list and stop it before we have answered.
    await queue.run(session.sid, () => store.record(session.sid, "begin", entry));
  }

  /** The next turn of a session. A refusal leaves all of the last one as it was. */
  async send(sid: string, text: string, options: SendOptions = {}): Promise<Answer> {
    const { store, places } = this.#parts;
    if (store.get(sid)?.get("multi_turn") === false) return refusal(400, "acp session cannot send");
    await caughtUp(); // Its agent may be gone already, and then the message has to go to a new one.
    const session = places.get(sid);
    const claimed = session?.claim() ?? "ending";
    if (claimed === "busy") return refusal(409, BUSY);
    if (session === undefined || claimed === "ending") return this.#reopened(sid, text, session, options);
    const told = session.target === null ? {} : sentOptions(session.target, options);
    let refused: Answer | null = null;
    let hasBegun = false;
    try {
      refused = await this.#recordNext(session, told);
      hasBegun = refused === null;
    } finally {
      if (!hasBegun) session.rest(store.get(sid)?.get("activity") === "failed");
    }
    return refused ?? this.#runNext(session, text, options, told);
  }

  #runNext(session: AcpSession, text: string, options: SendOptions, told: SendOptions): Answer {
    session.run(text, false, told);
    const unused = (["model", "effort"] as const).filter((key) => options[key] !== undefined && !(key in told));
    const nulls = { model: options.model ?? null, effort: options.effort ?? null };
    return withIgnored({ status: 200, body: { ...DONE, sid: session.sid } }, nulls, unused);
  }

  /** Records the next turn of a session, or says why there is none. */
  #recordNext(session: AcpSession, more: Fields, keepWaiting = false): Promise<Answer | null> {
    const { store, queue, logs } = this.#parts;
    const { sid } = session;
    return queue.run(sid, async () => {
      await logs.checkOutput(sid); // Before the entry changes, or it would tell the words of the last turn as those of this one.
      const entry = store.get(sid);
      const problem = problemOf(entry);
      if (entry === undefined || problem !== null) return problem;
      const fields = {
        ...{ ...more, activity: "processing", expired: false, result: "", settled: false },
        ...{ duration_sec: null, process_exit_code: null, files: [], ...session.count },
      };
      if (!keepWaiting) await store.recordWithout(sid, "begin", ["waiting"]);
      await recordNextTurn(this.#parts, sid, entry, fields);
      return null;
    });
  }

  /** Opens a session that has ended again, for its next turn. `old` is its last process, if that is not gone yet. */
  async #reopened(sid: string, text: string, old: AcpSession | undefined, options: SendOptions): Promise<Answer> {
    const { store, places, folders, clock } = this.#parts;
    const end = clock.now() + START_MS + REOPEN_MS;
    const entry = store.get(sid);
    if (entry === undefined || !isTruthy(entry.get("session")) || isTruthy(entry.get("archived"))) return refusal(410, GONE);
    const target = await targetFor(this.#parts, entry, options);
    if ("status" in target) return target;
    const { folder, refusal: refused } = await folders.forNextTurn(entry.get("folder"));
    if (refused !== null) return refused;
    if (old !== undefined) await within(clock, LEAVE_MS, old.gone);
    if (places.get(sid) !== undefined || (await this.runsOn(sid, entry))) {
      // Without a process here, waiting for the turn would never help.
      return refusal(409, places.get(sid) === undefined ? RUNS_ON : BUSY);
    }
    const earlier = (asNumber(entry.get("reopened")) ?? 0) + 1;
    const session = new AcpSession(this.#parts, sid, { givesWay: entry.has("inbound"), earlier });
    const full = await places.take(session, { group: groupOf(target) });
    return full ?? this.#goesOn(session, { target, folder }, text, end, options);
  }

  /** The same with a place for it. If no turn begins, the entry stays as the last one has left it. */
  async #goesOn(session: AcpSession, job: Job, text: string, end: number, options: SendOptions): Promise<Answer> {
    const { store, queue } = this.#parts;
    const { sid } = session;
    const told = sentOptions(job.target, options);
    let callOff = (): void => undefined;
    let hasBegun = false;
    try {
      const refused = await queue.run(sid, async () => {
        // Only now: until it had the place, another turn or the clean-up could change the entry.
        const problem = problemOf(store.get(sid));
        if (problem === null) callOff = store.prepare(sid);
        return problem;
      });
      if (refused !== null) return refused;
      const conversation = pythonStr(store.get(sid)?.get("session") ?? null);
      const failure = await session.reopen(job, conversation, end).then(() => null, (error: unknown) => this.#whyNot(session, error));
      if (failure !== null) return failure;
      session.work();
      const late = await this.#recordNext(session, { ...entryAgain(job.target), ...told }, true);
      if (late !== null) return late;
      hasBegun = true;
    } finally {
      if (!hasBegun) await session.giveUp();
      callOff();
    }
    return this.#runNext(session, text, options, told);
  }

  /** Why no turn has begun: somebody has ended the session, or what went wrong. */
  async #whyNot(session: AcpSession, error: unknown): Promise<Answer> {
    const { store, places } = this.#parts;
    if (places.isClosed) return refusal(503, "paihuo is stopping");
    if (error instanceof LostError || isTruthy(store.get(session.sid)?.get("archived"))) return refusal(410, GONE);
    if (session.isClosed) return refusal(409, "acp session was stopped");
    return failed("acp reopen failed", await session.describe(error));
  }

  /** Ends the session, and with it the turn that runs. Some conversations stay. */
  async stop(sid: string): Promise<Answer> {
    const { store, queue } = this.#parts;
    let hasEnded = await this.end(sid);
    let runsOn = false;
    if (!hasEnded) {
      runsOn = await this.runsOn(sid, store.get(sid));
      await queue.run(sid, () => this.#settle(sid));
      hasEnded = await this.end(sid); // A /send may have been faster than that.
    }
    if (!hasEnded && runsOn) return refusal(409, RUNS_ON);
    const entry = store.get(sid);
    const isKept = isTruthy(entry?.get("session")) && !isTruthy(entry?.get("archived"));
    const goesOn = entry !== undefined && isKept && !("status" in (await targetFor(this.#parts, entry)));
    return { status: 200, body: goesOn ? { ...DONE, note: STAYS } : DONE };
  }

  /** Whether the session has a process here, or is about to: also an idle one. */
  runs(sid: string): boolean {
    return this.#parts.places.get(sid) !== undefined;
  }

  /** Ends the process of a session, and waits until that is recorded. False if it has none. */
  async end(sid: string): Promise<boolean> {
    const session = this.#parts.places.get(sid);
    await session?.stop("");
    return session !== undefined;
  }

  /**
   * Whether an agent that an earlier paihuo has started is still there: it has the lock of the log
   * of its errors. It should end when paihuo has crashed, but may need a moment for that. For one
   * that cannot go on nobody asks, as in the Python version.
   */
  async runsOn(sid: string, entry: Entry | undefined): Promise<boolean> {
    const { logs, clock } = this.#parts;
    if (!isKind(entry, "acp") || !isTruthy(entry?.get("session"))) return false;
    const end = clock.now() + LEAVE_MS;
    while (await isLocked(logs.errors(sid))) {
      if (this.runs(sid) || clock.now() >= end) return true; // Or it is one of ours.
      await sleep(clock, LOOK_MS);
    }
    return false;
  }

  /** For a session that has no process to end: it is over, whatever its entry says. */
  async #settle(sid: string): Promise<void> {
    const { store, logs, clock } = this.#parts;
    const entry = store.get(sid);
    if (entry === undefined || this.runs(sid)) return;
    const fields = { expired: true, ...(entry.get("activity") === "failed" ? {} : { activity: "done" }) };
    await store.record(sid, "stop", await withInbound(sid, entry, fields, logs, clock));
  }
}

/** Why a session takes no message, as far as its entry tells. */
function problemOf(entry: Entry | undefined): Answer | null {
  if (entry === undefined || isTruthy(entry.get("removed"))) return refusal(404, "sid not found");
  return isTruthy(entry.get("archived")) ? refusal(410, GONE) : null;
}

function failed(error: string, stderr: string): Answer {
  return { status: 502, body: { error, stderr, exit_code: 1, stdout: "" } };
}
