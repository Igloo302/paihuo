/**
 * The tasks that A2A clients give to our agents.
 *
 * A context of a client is a session here, and each of its turns is a task of its own. A client
 * sees only what has begun over A2A, and only with the agent that it asks: /start has the others.
 */

import { createdSeconds } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { isTruthy } from "../os/json.ts";
import type { Queue } from "../os/queue.ts";
import { firstCharacters, oneLine } from "../os/text.ts";
import { A2aError, wrongField } from "./a2a-protocol.ts";
import type { A2aState } from "./a2a-protocol.ts";
import type { Acp } from "./acp.ts";
import type { Answer, Caller } from "./answer.ts";
import type { Cli } from "./cli.ts";
import { withReport } from "./cli-words.ts";
import type { ControlPlane } from "./control-plane.ts";
import type { Entry } from "./frozen.ts";
import { contextOf, inboundText, inboundTurn, inboundTurns } from "./inbound.ts";
import type { InboundText, InboundTurn } from "./inbound.ts";
import type { Logs } from "./logs.ts";
import type { Store } from "./store.ts";
import { changesOf, onceSaved, untilOver } from "./until-over.ts";

const REASON_MAX = 300;
const FORGOTTEN = "new session: the agent does not remember the earlier tasks";
/** Of an agent that would forget everything in a new session. */
const NOT_NOW: readonly number[] = [429, 502, 503];

/** A message of a client. */
export interface TaskQuestion {
  /** An `acp:` or `cli:` target. */
  readonly target: string;
  readonly text: string;
  readonly report: boolean;
  readonly run: string | null;
  readonly folder: string | null;
  /** Null for a new conversation. */
  readonly context: string | null;
  /** The task that the message is for. None of ours takes any. */
  readonly task: string | null;
  /** Whether the answer comes when the task is over, and not when it has begun. */
  readonly isWaiting: boolean;
}

export interface ClientTask {
  readonly id: string;
  readonly sid: string;
  readonly context: string;
  readonly state: A2aState;
  readonly changed: string;
  /** Its conclusion; "" if there is none. */
  readonly result: string;
  /** Null for a task that still runs, or if nobody has asked for the words of the agent. */
  readonly said: InboundText | null;
  readonly note: string | null;
}

/** Where a task has its place in a list: the last one that has changed comes first. */
export interface TaskPlace {
  readonly changed: string;
  readonly id: string;
}

export interface TaskListQuestion {
  readonly target: string;
  /** Null stands for all. */
  readonly context: string | null;
  readonly state: string | null;
  /** In seconds since 1970. */
  readonly since: number | null;
  readonly size: number;
  /** The last task of the page before. */
  readonly after: TaskPlace | null;
  readonly withTexts: boolean;
}

export interface TaskList {
  readonly tasks: readonly ClientTask[];
  /** The last one of them if there are more, else null. */
  readonly last: TaskPlace | null;
  /** How many there are on all pages. */
  readonly count: number;
}

export interface ClientTaskParts {
  readonly store: Store;
  readonly logs: Logs;
  readonly clock: Clock;
  /** In which everything that needs a session for itself waits for its turn. */
  readonly queue: Queue;
  /** Aborted when paihuo ends. */
  readonly ending: AbortSignal;
  readonly acp: Acp;
  readonly cli: Cli;
  readonly control: ControlPlane;
}

/** A task and the entry of its session, both of one moment. */
interface Found {
  readonly sid: string;
  /** Of the turn. */
  readonly number: number;
  readonly entry: Entry;
  readonly turn: InboundTurn;
}

/** What it cannot do is an A2aError. */
export class ClientTasks {
  readonly #parts: ClientTaskParts;
  /** The contexts in which a message is about to begin something. */
  readonly #starting = new Set<string>();

  constructor(parts: ClientTaskParts) {
    this.#parts = parts;
  }

  /** Gives the message to the agent. That goes on if nobody waits for the answer any more. */
  async send(caller: Caller, question: TaskQuestion): Promise<ClientTask> {
    const { target, isWaiting } = question;
    if (question.task !== null) this.#refuse(question.task, question);
    const { sid, number } = await this.#dispatch(question, question.context ?? crypto.randomUUID());
    if (isWaiting) await this.#untilOver(caller, sid, number);
    return this.get(target, idOf(sid, number));
  }

  async get(target: string, id: string): Promise<ClientTask> {
    return onceSaved(this.#parts.store, this.#task(this.#find(target, id), true));
  }

  /** Ends a task that runs, and with it the session, as /stop does. */
  async cancel(target: string, id: string): Promise<ClientTask> {
    const { sid, turn } = this.#find(target, id);
    const wasRunning = turn.state === "working";
    // It ends the turn that runs at this moment, and that is this one: nothing has come in between.
    if (wasRunning) await this.#runnerOf(target).stop(sid);
    const { state } = this.#find(target, id).turn;
    if (!wasRunning || state === "completed" || state === "failed") throw new A2aError("TASK_NOT_CANCELABLE", `The task is already ${state}`);
    return this.get(target, id);
  }

  async list({ target, context, state, since, size, after, withTexts }: TaskListQuestion): Promise<TaskList> {
    const isWanted = ({ turn }: Found): boolean => {
      return (state === null || turn.state === state) && (since === null || (createdSeconds(turn.changed) ?? -Infinity) >= since);
    };
    const sessions = this.#sessions(target).filter(([, entry]) => !isTruthy(entry.get("archived")) && (context === null || contextOf(entry)?.context === context));
    const all = sessions.flatMap(([sid, entry]) => turnsOf(sid, entry)).filter(isWanted).map((found) => ({ found, place: placeOf(found) }));
    const rows = all.sort((one, other) => compared(other.place, one.place));
    const rest = after === null ? rows : rows.filter(({ place }) => compared(place, after) < 0);
    const page = rest.slice(0, size);
    const tasks: ClientTask[] = [];
    for (const { found } of page) tasks.push(await this.#task(found, withTexts)); // Not all at once: a log may be large.
    const last = rest.length > size ? (page.at(-1)?.place ?? null) : null;
    return onceSaved(this.#parts.store, { tasks, last, count: rows.length });
  }

  /** The sessions that such clients have begun with an agent, the newest first. */
  #sessions(target: string): (readonly [string, Entry])[] {
    return this.#parts.store.entries().filter(([, entry]) => entry.get("target") === target && contextOf(entry) !== undefined).reverse();
  }

  #find(target: string, id: string): Found {
    const [sid = ""] = id.split(".", 1);
    const entry = this.#parts.store.get(sid);
    const isOurs = entry?.get("target") === target && contextOf(entry) !== undefined;
    const found = entry !== undefined && isOurs ? turnsOf(sid, entry).find(({ number }) => idOf(sid, number) === id) : undefined;
    if (found === undefined) throw new A2aError("TASK_NOT_FOUND", "Task not found");
    return found;
  }

  async #task({ sid, number, entry, turn }: Found, isFull: boolean): Promise<ClientTask> {
    const { store, logs, queue } = this.#parts;
    const { context = "", note = null } = contextOf(entry) ?? {};
    const isOver = turn.state !== "working";
    const said = isFull && isOver ? await queue.run(sid, () => inboundText(sid, number, turn, store.get(sid), logs)) : null;
    const { state, changed, result } = turn;
    return { id: idOf(sid, number), sid, context, state, changed, result, said, note: number === 1 ? note : null };
  }

  /** Only a task that asks for something takes a message, and none of ours does. */
  #refuse(id: string, { target, context }: TaskQuestion): never {
    const { entry, turn } = this.#find(target, id);
    const known = contextOf(entry)?.context ?? "";
    if (context !== null && context !== known) throw wrongField("message.contextId", "is not the context of this task");
    const why = turn.state === "working" ? "The task is still running" : `The task is finished; send without taskId to continue context ${known}`;
    throw new A2aError("UNSUPPORTED_OPERATION", why);
  }

  /** Begins the next turn of a conversation. */
  async #dispatch(question: TaskQuestion, context: string): Promise<{ readonly sid: string; readonly number: number }> {
    const { target } = question;
    const key = `${context} ${target}`; // There is no space in a context.
    if (this.#starting.has(key)) throw new A2aError("UNSUPPORTED_OPERATION", "Another message in this context is being started");
    this.#starting.add(key);
    try {
      const text = question.report ? withReport(question.text) : question.text;
      const last = this.#sessions(target).find(([, entry]) => contextOf(entry)?.context === context);
      const next = last === undefined ? null : await this.#goOn(last[0], last[1], target, text);
      if (next !== null) return next;
      if (this.#parts.control.paused) throw new A2aError("INTERNAL_ERROR", "dispatch paused");
      return await this.#begin({ ...question, text }, context, last === undefined ? null : FORGOTTEN);
    } finally {
      this.#starting.delete(key);
    }
  }

  /** Gives a session its next turn. Null if it takes none any more. */
  async #goOn(sid: string, before: Entry, target: string, text: string): Promise<{ readonly sid: string; readonly number: number } | null> {
    const { store } = this.#parts;
    const isBusy = (entry: Entry | undefined): boolean => inboundTurn(entry, inboundTurns(entry).length)?.state === "working";
    const { status, body } = isBusy(before) ? { status: 409, body: {} } : await this.#runnerOf(target).send(sid, text);
    const now = store.get(sid);
    const number = inboundTurns(now).length;
    // It is ours: until its agent has said something, nobody else can begin one.
    if (status === 200) return { sid, number };
    if (NOT_NOW.includes(status)) throw failureOf(body);
    if (status !== 409) return null;
    // Somebody may have gone on with it by its sid. If nobody has, something else is in the way.
    const isRunning = !("error" in body) || isBusy(now);
    throw new A2aError("UNSUPPORTED_OPERATION", isRunning ? `A task is still running in this context: ${idOf(sid, number)}` : String(body["error"]));
  }

  async #begin({ target, text, run, folder }: TaskQuestion, context: string, note: string | null): Promise<{ readonly sid: string; readonly number: number }> {
    const { acp, cli } = this.#parts;
    const task = { name: target.slice(target.indexOf(":") + 1), text, run, folder, inbound: { context, note } };
    const { status, body } = await (isAcp(target) ? acp.start({ ...task, kind: "acp", model: null, effort: null }) : cli.start(task));
    if (status === 200) return { sid: String(body["sid"]), number: 1 };
    const [, problem = null] = /^folder (.*)$/s.exec(String(body["error"])) ?? [];
    throw problem === null ? failureOf(body) : wrongField("metadata.paihuo.folder", problem);
  }

  /** Until a task is over, or paihuo ends. */
  async #untilOver(caller: Caller, sid: string, number: number): Promise<void> {
    const { store } = this.#parts;
    await untilOver(this.#parts, caller, changesOf(store, [sid]), Infinity, () => {
      return { isOver: inboundTurn(store.get(sid), number)?.state !== "working", answer: () => ({ status: 200, body: {} }) };
    });
  }

  #runnerOf(target: string): Acp | Cli {
    return isAcp(target) ? this.#parts.acp : this.#parts.cli;
  }
}

function isAcp(target: string): boolean {
  return target.startsWith("acp:");
}

/** That of the first turn is the sid. */
function idOf(sid: string, number: number): string {
  return number === 1 ? sid : `${sid}.${number}`;
}

function turnsOf(sid: string, entry: Entry): Found[] {
  return inboundTurns(entry).flatMap((_, index) => {
    const turn = inboundTurn(entry, index + 1);
    return turn === undefined ? [] : [{ sid, number: index + 1, entry, turn }];
  });
}

function placeOf({ sid, number, turn }: Found): TaskPlace {
  return { changed: turn.changed, id: idOf(sid, number) };
}

/** Below 0 if the first one is older. Of the same time, the id decides. */
function compared(one: TaskPlace, other: TaskPlace): number {
  if (one.changed !== other.changed) return one.changed < other.changed ? -1 : 1;
  return one.id === other.id ? 0 : one.id < other.id ? -1 : 1;
}

/** Why the agent does not take the message now, in one line. */
function failureOf(body: Answer["body"]): A2aError {
  const words = [body["error"], body["stderr"]].filter((text) => typeof text === "string" && text !== "").join(": ");
  return new A2aError("INTERNAL_ERROR", firstCharacters(oneLine(words), REASON_MAX));
}
