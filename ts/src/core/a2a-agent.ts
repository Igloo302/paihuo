/**
 * A conversation with an agent that some other program offers over A2A, here or on another machine.
 *
 * Nothing from this machine goes out but the text and the token, and each question goes to the
 * machine in the config, whatever the card of the agent says. A message is never sent twice: it
 * could run twice.
 */

import type { Clock } from "../os/clock.ts";
import type { Answer } from "../os/http-client.ts";
import { JsonError, asNumber, isJsonObject, pythonJsonIn, pythonStr } from "../os/json.ts";
import type { JsonObject, JsonValue, Writable } from "../os/json.ts";
import { oneLine, strictText } from "../os/text.ts";
import { originOf } from "../os/url.ts";
import { A2A_CODES, A2A_ENDS, A2A_OLD_METHODS, envelope, textParts } from "./a2a-protocol.ts";
import { answerIn, cardPlaces, chooseInterface, isId, isTask, objectsIn, stateIn } from "./a2a-words.ts";
import type { Interface } from "./a2a-words.ts";
import type { Remote } from "./a2a-remote.ts";
import { RemoteError, askRemote, checkStatus, meaningOf, tokenFor, withoutToken } from "./remote.ts";
import type { TokenParts } from "./remote.ts";
import { orElse } from "./session.ts";
import type { A2aTarget } from "./targets.ts";

const OLD = "0.3";
/** Bytes of a card, and of any other answer. */
const [CARD_MAX, ANSWER_MAX] = [1_000_000, 5_000_000];
/** Levels of an answer. As for the messages of ACP agents: our stack has an end. */
const DEPTH_MAX = 1000;
/** So many messages of the past an agent may put into an answer. */
const HISTORY = 10;

/** How long things may take, in milliseconds, but for the turn itself. */
export interface Pace {
  readonly discoverMs: number;
  /** For the state of a task, at first. */
  readonly callMs: number;
  /** For the end of a task, or of several. */
  readonly cancelMs: number;
  /** For the answer to a message, if somebody stops the turn before that has come. */
  readonly settleMs: number;
  /** Between two questions for the state of a task: at first, and at most. */
  readonly pollMs: number;
  readonly pollMaxMs: number;
}
export const PACE: Pace = { discoverMs: 10_000, callMs: 30_000, cancelMs: 5000, settleMs: 1000, pollMs: 1000, pollMaxMs: 10_000 };

export interface AgentParts extends TokenParts {
  readonly clock: Clock;
  /** Other times are for tests. */
  readonly pace?: Pace;
}

type Method = "SendMessage" | "GetTask" | "CancelTask" | "ListTasks";
type Params = { readonly [name: string]: Writable };

export class A2aAgent {
  readonly #clock: Clock;
  readonly #pace: Pace;
  readonly #target: A2aTarget;
  readonly #token: string | null;
  readonly #signal: AbortSignal;
  #remote: Remote;
  /** Whether nobody has had a message in this conversation yet. */
  #isNew = false;

  /** Reads the card, for a new conversation. RemoteError says why there is none; `signal` ends all questions. */
  static async meet(parts: AgentParts, target: A2aTarget, signal: AbortSignal): Promise<A2aAgent> {
    // An own context: it is what we can look for without the id of a task.
    const nowhere = { path: "/", version: "1.0", tenant: "", url: target.url, context: crypto.randomUUID(), task: "", open: false };
    const agent = await A2aAgent.again(parts, target, nowhere, signal);
    try {
      agent.#remote = { ...agent.#remote, ...(await agent.#discover()) };
      agent.#isNew = true;
      return agent;
    } catch (error) {
      throw error instanceof RemoteError ? new RemoteError(agent.clean(error.message), error) : error;
    }
  }

  /** Goes on with a conversation. RemoteError if there is no token for it. */
  static async again(parts: AgentParts, target: A2aTarget, remote: Remote, signal: AbortSignal): Promise<A2aAgent> {
    return new A2aAgent(parts, target, await tokenFor(target, parts), remote, signal);
  }

  private constructor({ clock, pace = PACE }: AgentParts, target: A2aTarget, token: string | null, remote: Remote, signal: AbortSignal) {
    this.#clock = clock;
    this.#pace = pace;
    this.#target = target;
    this.#token = token;
    this.#remote = remote;
    this.#signal = signal;
  }

  get remote(): Remote {
    return this.#remote;
  }

  /** What the agent says, for a log or an answer: without our token. */
  clean(text: string): string {
    return withoutToken(text, this.#token);
  }

  /** Sends a message. The answer may come at once, or when the agent has finished. `left` says how long it may take. */
  async say(text: string, left: () => number): Promise<JsonObject> {
    const { context, task } = this.#remote;
    const message = {
      ...{ messageId: crypto.randomUUID(), role: this.#isOld ? "user" : "ROLE_USER", parts: textParts(text, this.#isOld) },
      ...(this.#isOld ? { kind: "message" } : {}),
      ...(context === "" ? {} : { contextId: context }),
      ...(task === "" ? {} : { taskId: task }),
    };
    const configuration = { ...(this.#isOld ? { blocking: false } : { returnImmediately: true }), historyLength: HISTORY };
    try {
      return answerIn(await this.#call("SendMessage", { message, configuration }, left()));
    } catch (error) {
      if (!isError(error, "INVALID_PARAMS") || !this.#isNew) throw error;
    }
    // Some agents know only contexts of their own, and this error came before any work.
    this.#isNew = false;
    this.#remote = { ...this.#remote, context: "" };
    return this.say(text, left);
  }

  /** What there is to say about the task now. */
  async look(ms: number): Promise<JsonObject> {
    return answerIn(await this.#call("GetTask", { id: this.#remote.task, historyLength: HISTORY }, ms));
  }

  /** Remembers what an answer says about the conversation. True if that is news. */
  keep(answer: JsonObject, isOpen: boolean): boolean {
    const [task, context] = [isTask(answer) ? answer.get("id") : null, answer.get("contextId")];
    const before = this.#remote;
    this.#remote = { ...before, task: isId(task) ? task : before.task, context: isId(context) ? context : before.context, open: isOpen };
    return before.task !== this.#remote.task || before.context !== this.#remote.context || before.open !== isOpen;
  }

  /**
   * Asks the agent to stop. True if it says that nothing runs any more. `isOver` tells whether it
   * has said so to somebody else meanwhile.
   */
  async cancel(isOver: () => boolean = () => false): Promise<boolean> {
    const end = this.#clock.now() + this.#pace.cancelMs;
    const { task } = this.#remote;
    const tasks = task === "" ? await this.#openTasks() : [task];
    let sure = 0;
    for (const id of tasks) {
      const ms = end - this.#clock.now();
      if (ms <= 0) break; // There may be thousands of them.
      const answer = await noError(this.#call("CancelTask", { id }, ms).then(answerIn));
      if (answer !== null && A2A_ENDS.includes(stateIn(answer))) sure += 1;
    }
    return (sure > 0 && sure === tasks.length) || isOver();
  }

  /**
   * The ids of the tasks that an agent works on while it still holds the message. Version 0.3 has
   * no such list, and without a context it would hold the tasks of others.
   */
  async #openTasks(): Promise<string[]> {
    const { context } = this.#remote;
    if (context === "" || this.#isOld) return [];
    const found = await noError(this.#call("ListTasks", { contextId: context }, this.#pace.cancelMs / 2));
    const tasks = objectsIn(isJsonObject(found) ? found.get("tasks") : null).filter((task) => isTask(task) && task.get("contextId") === context);
    return tasks.filter((task) => !A2A_ENDS.includes(stateIn(task))).map((task) => task.get("id")).filter(isId);
  }

  get #isOld(): boolean {
    return this.#remote.version === OLD;
  }

  async #discover(): Promise<Interface> {
    const end = this.#clock.now() + this.#pace.discoverMs;
    const { cards, shown } = cardPlaces(this.#target.url);
    for (const { path, url } of cards) {
      const { status, body } = await this.#ask(path, end - this.#clock.now(), CARD_MAX);
      if (status === 404) continue;
      checkStatus(status);
      const text = strictText(body);
      const card = text === null ? undefined : pythonJsonIn(text);
      if (!isJsonObject(card)) throw new RemoteError("invalid Agent Card: not a JSON object");
      return chooseInterface(card, url);
    }
    throw new RemoteError(`no Agent Card under ${shown} (HTTP 404)`);
  }

  /** The result of one request of JSON-RPC. */
  async #call(method: Method, params: Params, ms: number): Promise<JsonValue> {
    const { path, tenant } = this.#remote;
    const id = crypto.randomUUID();
    const name = this.#isOld && method !== "ListTasks" ? A2A_OLD_METHODS[method] : method;
    const body = envelope(id, { method: name, params: tenant === "" ? params : { ...params, tenant } });
    const answer = await this.#ask(path, ms, ANSWER_MAX, body).catch((error: unknown) => {
      if (!(error instanceof RemoteError) || !["lost", "late"].includes(error.how)) throw error;
      throw new RemoteError(`${error.message}; the remote agent may still be working`, error);
    });
    return resultIn(answer, id);
  }

  #ask(path: string, limitMs: number, most: number, body?: Writable): Promise<Answer> {
    const question = { to: originOf(this.#target.url), path, token: this.#token, limitMs, most, signal: this.#signal };
    const more = { "A2A-Version": this.#remote.version };
    return askRemote({ ...question, more, ...(body === undefined ? {} : { body }) }, this.#clock);
  }
}

/** The result in the answer to the request with this id. RemoteError if there is none. */
export function resultIn({ status, body }: Answer, id: string): JsonValue {
  const reply = replyIn(body);
  const known = isJsonObject(reply) && reply.get("jsonrpc") === "2.0" ? reply : null;
  const error = known?.get("error");
  if (isJsonObject(error) && status !== 401 && status !== 403) {
    const code = error.get("code") ?? null;
    const words = oneLine(pythonStr(orElse(error.get("message"), ""))) || "error";
    throw new RemoteError(`${words} (${pythonStr(code)})`, { ...meaningOf(status), code });
  }
  checkStatus(status);
  if (reply === null) throw new RemoteError("invalid answer: not JSON");
  const result = known?.get("id") === id ? known.get("result") : undefined;
  if (result === undefined) throw new RemoteError("invalid answer: not a reply to this request");
  return result;
}

/** Null if it is no JSON. */
function replyIn(body: Buffer): JsonValue {
  const text = strictText(body);
  try {
    return (text === null ? null : pythonJsonIn(text, DEPTH_MAX)) ?? null;
  } catch (error) {
    throw error instanceof JsonError ? new RemoteError("invalid answer: nested too deeply") : error;
  }
}

/** Whether an agent has answered with this error. */
export function isError(error: unknown, name: keyof typeof A2A_CODES): boolean {
  return error instanceof RemoteError && asNumber(error.code) === A2A_CODES[name];
}

/** What it gives, or null if the agent gives no usable answer. */
async function noError<T>(work: Promise<T>): Promise<T | null> {
  try {
    return await work;
  } catch (error) {
    if (error instanceof RemoteError) return null;
    throw error;
  }
}
