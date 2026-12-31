/** What an agent says in one turn: its words go into the log, and it is known whether a tool runs. */

import { unlinkSync } from "node:fs";

import { LimitedLog } from "../os/files.ts";
import { isJsonObject, isTruthy, writeJson } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { splitHalf } from "../os/text.ts";
import type { HandedFiles } from "./handed-files.ts";

const TOOL_KINDS: readonly (JsonValue | undefined)[] = ["tool_call", "tool_call_update"];
const TOOL_IS_OVER: readonly (JsonValue | undefined)[] = ["completed", "failed"];

/** Whoever takes the links to files. Others than plugins may send some too, but that hands nothing back. */
export type FileTaker = Pick<HandedFiles, "take" | "end" | "paths">;

/** An error, which may be anything. */
export interface Fault {
  readonly error: unknown;
}

/** It goes on to listen after the end of the turn: late words get into the same log, until the next one begins. */
export class SaidText {
  readonly #log: LimitedLog;
  readonly #files: FileTaker | null;
  /** Not in the log yet. An agent may send each word on its own, and there are thousands. */
  #waiting = "";
  /** What has come after the end of the turn, as long as that is not recorded. */
  #late: string | null = null;
  #hasWords = false;
  #isAtLineStart = true;
  /** The `messageId` of the last words. */
  #message: JsonValue = null;
  #hadTool = false;
  readonly #openTools = new Set<string>();

  constructor(log: LimitedLog, files: FileTaker | null) {
    this.#log = log;
    this.#files = files;
  }

  /** The files that it has handed back in this turn. */
  get files(): readonly string[] {
    return this.#files?.paths ?? [];
  }

  /** Whether a tool still runs. As long as one does, the agent may say nothing. */
  get hasOpenTool(): boolean {
    return this.#openTools.size > 0;
  }

  /** Takes the `update` of a session/update. Its words are in the log after the next flush(). Of a file it has to look first where that is. */
  hear(update: JsonObject): Promise<unknown> | undefined {
    const kind = update.get("sessionUpdate");
    if (TOOL_KINDS.includes(kind)) this.#noteTool(update, kind === "tool_call");
    if (kind !== "agent_message_chunk") return undefined;
    const content = update.get("content");
    const text = wordsIn(content);
    if (text !== "") this.#add(text, update.get("messageId") ?? null);
    return isJsonObject(content) && content.get("type") === "resource_link" ? this.#files?.take(content) : undefined;
  }

  /**
   * The turn is over at this very moment. What comes from now on is not in the log before
   * release(). If what came before cannot be written, this fails, and the turn with it: its end
   * must not count without its conclusion.
   */
  hold(): void {
    this.flush();
    this.#late ??= "";
    this.#files?.end();
  }

  /** The end is recorded. Returns why what has come since then could not be written, or null. */
  release(): Fault | null {
    this.#waiting += this.#late ?? "";
    this.#late = null;
    return faultOf(() => this.flush());
  }

  /** Writes what it has heard. An error is that of the disk. */
  flush(): void {
    const text = this.#waiting;
    this.#waiting = "";
    if (text !== "") this.#log.append(text);
  }

  /** The same at the end of the turn: the other half of a character does not come any more. */
  end(): void {
    this.flush();
    this.#log.end();
  }

  #add(text: string, message: JsonValue): void {
    // A new message begins on a line of its own, or its RESULT: would not be found. The id is
    // optional; without one, a tool call separates two messages.
    const hasId = message !== null || this.#message !== null;
    const isNew = hasId ? !isSame(message, this.#message) : this.#hadTool;
    this.#message = message;
    this.#hadTool = false;
    const words = isNew && this.#hasWords && !this.#isAtLineStart ? `\n${text}` : text;
    if (this.#late === null) this.#waiting += words;
    else this.#late += words;
    const [whole] = splitHalf(text);
    if (whole === "") return;
    this.#hasWords = true;
    this.#isAtLineStart = whole.endsWith("\n");
  }

  #noteTool(update: JsonObject, isCall: boolean): void {
    this.#hadTool ||= isCall;
    const [id, status] = [update.get("toolCallId"), update.get("status")];
    if (typeof id !== "string") return;
    // Some agents leave a tool "pending" until it has completed.
    if (TOOL_IS_OVER.includes(status)) this.#openTools.delete(id);
    else if (isCall || isTruthy(status)) this.#openTools.add(id);
  }
}

/** For the next turn of a session: its log is empty, unless that did not work. */
export function listenAnew(path: string, files: FileTaker | null): { readonly said: SaidText; readonly fault: Fault | null } {
  const log = new LimitedLog(path);
  const said = new SaidText(log, files);
  const fault = faultOf(() => log.begin());
  // A full disk may refuse to empty a file but not to remove it, and that needs no descriptor either.
  const isGone = fault !== null && faultOf(() => unlinkSync(path)) === null;
  return { said, fault: isGone ? null : fault }; // The first words make a new one, or tell what is wrong.
}

function faultOf(work: () => void): Fault | null {
  try {
    work();
    return null;
  } catch (error) {
    return { error };
  }
}

/** Whether two ids are equal. They should be texts, but may be anything. */
function isSame(one: JsonValue, other: JsonValue): boolean {
  return one === other || writeJson(one) === writeJson(other);
}

function wordsIn(content: JsonValue | undefined): string {
  const text = isJsonObject(content) ? content.get("text") : content;
  return typeof text === "string" ? text : "";
}
