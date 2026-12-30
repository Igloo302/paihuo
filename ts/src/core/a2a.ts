/**
 * The sessions with a2a: targets: agents that some other program offers over A2A.
 *
 * Between two turns nothing of such a session is here but its entry: it needs no place, and a
 * restart does not end it. Only /stop and /archive do.
 */

import { utcStamp } from "../os/clock.ts";
import { describeError, errorCode } from "../os/errors.ts";
import { isJsonObject, isTruthy, pythonStr, writeJson } from "../os/json.ts";
import type { JsonObject } from "../os/json.ts";
import type { Queue } from "../os/queue.ts";
import { firstCharacters } from "../os/text.ts";
import { originOf } from "../os/url.ts";
import { A2aAgent } from "./a2a-agent.ts";
import { remoteField, remoteIn } from "./a2a-remote.ts";
import type { Remote } from "./a2a-remote.ts";
import { A2aTurn, NOT_SURE } from "./a2a-turn.ts";
import type { TurnParts } from "./a2a-turn.ts";
import { WORDS_MAX, refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { DONE } from "./cli.ts";
import type { NewTask } from "./cli.ts";
import { PREVIEW_MAX } from "./cli-words.ts";
import { withFields } from "./frozen.ts";
import type { Entry } from "./frozen.ts";
import type { Line } from "./places.ts";
import { RemoteError } from "./remote.ts";
import type { A2aTarget, Targets } from "./targets.ts";

const UNKNOWN = refusal(400, "unknown a2a target");
const EXPIRED = refusal(410, "a2a session expired");
const GONE = refusal(410, "a2a target is gone");
const STOPPING = refusal(503, "paihuo is stopping");

export interface A2aParts extends TurnParts {
  readonly targets: Targets;
  /** In which everything that needs a session for itself waits for its turn. */
  readonly queue: Queue;
}

export class A2a {
  readonly #parts: A2aParts;

  constructor(parts: A2aParts) {
    this.#parts = parts;
  }

  /**
   * Reads the card of the agent and begins. It answers as soon as the session is on the disk; what
   * the agent says to the message shows in the session. If there is no place for it, it is
   * refused, or with `line` waits there for one.
   */
  async start({ name, text, run }: Omit<NewTask, "folder">, line: Line | null = null): Promise<Answer> {
    const { store, targets, remotes, queue, logs, clock } = this.#parts;
    if ((await targets.a2aTarget(name)) === undefined) return UNKNOWN;
    const turn = new A2aTurn(this.#parts, `a2a-${crypto.randomUUID()}`);
    const { sid } = turn;
    const full = await remotes.take(turn, { line });
    if (full !== null) return full;
    try {
      const target = await targets.a2aTarget(name); // It may not be there any more.
      if (target === undefined) return UNKNOWN;
      const remote = await turn.meet(target);
      const entry = {
        ...{ target: `a2a:${name}`, run, at: utcStamp(clock.date()), kind: "a2a", activity: "processing", result: "" },
        ...{ preview: firstCharacters(text, PREVIEW_MAX), expired: false, remote: remoteField(remote) },
      };
      await logs.prepare();
      // In the queue too: somebody may see it in the list and stop it before we have answered.
      await queue.run(sid, () => store.record(sid, "begin", entry));
      turn.begin(text, target.timeout);
    } catch (error) {
      return remotes.isClosed ? STOPPING : failed("a2a start failed", error);
    } finally {
      turn.giveUp(); // If it has not begun.
    }
    const body = { ...DONE, stdout: writeJson({ sid }), sid };
    return { status: 200, body: run === null ? body : { ...body, run } };
  }

  /** The next message, or the answer to a question of the agent. A refusal leaves all of the last turn as it was. */
  async send(sid: string, text: string): Promise<Answer> {
    const { store, logs, remotes, queue } = this.#parts;
    const turn = new A2aTurn(this.#parts, sid);
    const full = await remotes.take(turn);
    if (full !== null) return full;
    try {
      // Only now: until it had the place, another turn could change the entry.
      const entry = store.get(sid);
      if (hasExpired(entry)) return EXPIRED;
      const [target, remote] = [await this.#targetOf(entry), remoteIn(entry)];
      if (target === undefined || remote === null) return GONE;
      const question = remote.open ? await logs.read(sid) : null;
      // A task that is over takes no messages.
      const next = { ...remote, open: false, task: remote.open ? remote.task : "" };
      await turn.goOn(target, next, question);
      const hasEntry = await queue.run(sid, () => this.#recordNext(sid, next));
      if (!hasEntry) return EXPIRED;
      turn.begin(text, target.timeout);
    } catch (error) {
      if (error instanceof RemoteError) return failed("a2a send failed", error);
      throw error;
    } finally {
      turn.giveUp(); // If it has not begun.
    }
    return { status: 200, body: { ...DONE, sid } };
  }

  /** False if a stop or the clean-up has come before it. */
  async #recordNext(sid: string, remote: Remote): Promise<boolean> {
    const { store, logs } = this.#parts;
    const entry = store.get(sid);
    if (hasExpired(entry)) return false;
    await logs.prepare();
    const fields = { activity: "processing", attention: "", result: "", settled: false, duration_sec: null, remote: remoteField(remote, entry) };
    return (await store.record(sid, "begin", fields)) !== undefined;
  }

  /** The target of a session, unless it is gone or now names another machine. */
  async #targetOf(entry: Entry | undefined): Promise<A2aTarget | undefined> {
    const remote = remoteIn(entry);
    const target = await this.#parts.targets.a2aTarget(pythonStr(entry?.get("target") ?? null).slice("a2a:".length));
    return target !== undefined && remote !== null && isSamePlace(target.url, remote.url) ? target : undefined;
  }

  /** Ends the turn, if one runs, and the conversation. A question that is open is withdrawn. */
  async stop(sid: string): Promise<Answer> {
    const { queue } = this.#parts;
    await this.end(sid);
    const before = await queue.run(sid, () => this.#settle(sid));
    await this.end(sid); // A /send may have been faster than that.
    await this.withdraw(sid, before);
    return { status: 200, body: DONE };
  }

  /** The session is over, whatever its entry says. Returns the entry as it was. */
  async #settle(sid: string): Promise<Entry | undefined> {
    const { store } = this.#parts;
    const entry = store.get(sid);
    if (entry === undefined) return undefined;
    const ended = store.isRunning(sid) || entry.get("activity") === "failed" ? {} : { activity: "done" };
    await store.record(sid, "stop", { attention: "", expired: true, ...ended, ...withoutQuestion(entry) });
    return entry;
  }

  /** Asks the agent not to wait for an answer any more, if it does so in `entry`. That one is over already. */
  async withdraw(sid: string, entry: Entry | undefined): Promise<void> {
    const { store, logs, queue, say } = this.#parts;
    const remote = remoteIn(entry);
    if (!hasQuestion(entry) || (remote !== null && (await this.#isWithdrawn(entry, remote)))) return;
    await queue.run(sid, async () => {
      // The clean-up may be deleting its logs. A new line in one would stay for ever.
      if (store.get(sid) === undefined || isTruthy(store.get(sid)?.get("removed"))) return;
      await logs.addLastLine(sid, NOT_SURE).catch((error: unknown) => say(`cannot write a log: ${describeError(error)}`));
    });
  }

  async #isWithdrawn(entry: Entry | undefined, remote: Remote): Promise<boolean> {
    const target = await this.#targetOf(entry);
    if (target === undefined) return false;
    try {
      return await (await A2aAgent.again(this.#parts, target, remote, new AbortController().signal)).cancel();
    } catch (error) {
      if (error instanceof RemoteError) return false; // There is no token for it.
      throw error;
    }
  }

  /** Whether a turn of this session runs here, or is about to. */
  runs(sid: string): boolean {
    return this.#parts.remotes.get(sid) !== undefined;
  }

  /** Ends the turn of a session, and waits until that is recorded. False if none runs. */
  async end(sid: string): Promise<boolean> {
    const turn = this.#parts.remotes.get(sid);
    await turn?.stop("");
    return turn !== undefined;
  }

  /** Nothing of a turn stays on this machine when paihuo has crashed. */
  async runsOn(): Promise<boolean> {
    return false;
  }
}

function hasExpired(entry: Entry | undefined): boolean {
  return entry === undefined || isTruthy(entry.get("expired"));
}

/** Whether the agent waits for an answer, as far as an entry tells. */
function hasQuestion(entry: Entry | undefined): boolean {
  return withoutQuestion(entry).remote !== undefined;
}

/** What changes in an entry if nobody will answer the question of the agent. */
export function withoutQuestion(entry: Entry | undefined): { readonly remote?: JsonObject } {
  const remote = entry?.get("remote");
  return isJsonObject(remote) && isTruthy(remote.get("open")) ? { remote: withFields(remote, { open: false }) } : {};
}

function isSamePlace(url: string, other: string): boolean {
  const [one, two] = [originOf(url), originOf(other)];
  return one.protocol === two.protocol && one.host === two.host;
}

/** Why no turn has begun. An error is that of the agent, or of the disk. */
function failed(error: string, reason: unknown): Answer {
  if (!(reason instanceof RemoteError) && errorCode(reason) === "") throw reason; // It is a mistake of ours.
  const words = reason instanceof RemoteError ? reason.message : describeError(reason);
  return { status: 502, body: { error, stderr: firstCharacters(words, WORDS_MAX), exit_code: 1, stdout: "" } };
}
