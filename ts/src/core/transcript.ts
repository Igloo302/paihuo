/**
 * The original text of one conversation, as a file.
 *
 * It is read from where the program of the agent keeps it, and if that cannot be done, from the log
 * of paihuo. Nobody is asked anything: no agent gets a message, no model is called, and the source
 * stays as it is. The answer has the path of the file and never the text.
 */

import { utcStamp } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { isTruthy } from "../os/json.ts";
import type { JsonObject } from "../os/json.ts";
import { ShrunkError, stampOf } from "../os/lines.ts";
import { Queue } from "../os/queue.ts";
import { strip } from "../os/text.ts";
import { refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { UnreadableError, conversationId, findConversation, orUnreadable, programOf } from "./conversations.ts";
import type { Conversation, Program, Programs } from "./conversations.ts";
import type { Entry } from "./frozen.ts";
import { Gaps } from "./gaps.ts";
import { handoffId } from "./handoffs.ts";
import type { Coverage, Handoffs, Source, Written } from "./handoffs.ts";
import { textIn } from "./json-lines.ts";
import { readLatestTurn } from "./latest-turn.ts";
import type { Logs } from "./logs.ts";
import type { Plugins } from "./plugins.ts";
import { kindOf } from "./session.ts";
import { filesOf } from "./show.ts";
import { SpokenTurns } from "./spoken-turns.ts";
import type { Store } from "./store.ts";
import type { Targets } from "./targets.ts";

/** Goes into every id. Another number makes all files anew: after a change of what is read, or how. */
const FORMAT = "1";
/** How often a file is read that somebody cuts at the same time. */
const TRIES = 3;
const CLI = "cli:";
const FIELDS = ["sid", "target", "native_id"];

export interface TranscriptParts {
  readonly logs: Logs;
  readonly targets: Targets;
  readonly plugins: Plugins;
  readonly handoffs: Handoffs;
  readonly programs: Programs;
  readonly clock: Clock;
}

/** One of the two: a session of paihuo, or a conversation by its id in the program that has it. */
export type TranscriptQuestion = { readonly sid: string } | { readonly target: string; readonly nativeId: string };

/** What somebody asks for, or what is wrong with that. */
export function transcriptQuestion(fields: JsonObject): TranscriptQuestion | Answer {
  const wrong = FIELDS.find((name) => typeof (fields.get(name) ?? "") !== "string");
  if (wrong !== undefined) return refusal(400, `${wrong} must be a string`);
  const [sid = "", target = "", nativeId = ""] = FIELDS.map((name) => strip(textIn(fields, name) ?? ""));
  if (sid !== "") return target + nativeId === "" ? { sid } : refusal(400, "either sid, or target and native_id");
  if (target + nativeId === "") return refusal(400, "sid, or target and native_id, required");
  if (target === "" || nativeId === "") return refusal(400, target === "" ? "target required" : "native_id required");
  return { target, nativeId };
}

/** For a source that has no step yet. */
function cannotReadYet(what: string): Answer {
  return refusal(501, `conversations ${what} are not in the TypeScript version of paihuo yet`);
}

export class Transcripts {
  readonly #parts: TranscriptParts;
  /** One after the other: each may take the memory of a whole conversation. */
  readonly #queue = new Queue();
  /**
   * The latest state of a conversation, and the file that says the same, if that is from an earlier
   * one. Programs write more into a file than what was said.
   */
  readonly #same = new Map<string, readonly [state: string, file: string]>();

  constructor(parts: TranscriptParts) {
    this.#parts = parts;
  }

  /** Of a conversation that paihuo may never have heard of. */
  async ofNative(target: string, nativeId: string): Promise<Answer> {
    if (target.includes("/")) return cannotReadYet("on other machines");
    const program = await this.#programFor(target);
    if (typeof program !== "string") return program;
    const id = conversationId(nativeId);
    if (id === null) return refusal(400, "native_id must be a UUID");
    return answered(() => this.#original({ target, kind: "cli", sid: null }, program, id));
  }

  /** Of a session that was asked for with these words; `sid` is null if we do not have it. */
  async ofSid(store: Store, sid: string | null, asked: string): Promise<Answer> {
    const entry = sid === null ? undefined : store.get(sid);
    if (sid === null || entry === undefined) {
      return cannotReadYet(asked.includes("/") ? "on other machines" : "of Vibe Island");
    }
    // The clean-up is deleting its log, and would not see a new file.
    if (isTruthy(entry.get("removed"))) return refusal(404, "sid not found");
    return this.ofSession(sid, entry, store.isRunning(sid));
  }

  /** Of a session of ours, by its full sid. */
  async ofSession(sid: string, entry: Entry, isRunning: boolean): Promise<Answer> {
    const kind = kindOf(entry) ?? "";
    const about = { target: textIn(entry, "target") ?? kind, kind, sid };
    return answered(async () => {
      const found = await this.#ownOrWhy(about, entry);
      return typeof found === "string" ? this.#latest(about, entry, isRunning, found) : found;
    });
  }

  /** The program that keeps the conversations of a target, or why nobody can ask for one by its id. */
  async #programFor(target: string): Promise<Program | Answer> {
    const [kind = ""] = target.split(":", 1);
    const isOurs = ["acp", "a2a"].includes(kind) || (await this.#parts.plugins.find(kind)) !== undefined;
    if (!isOurs && !target.startsWith(CLI)) return cannotReadYet("of this target");
    const found = isOurs ? undefined : await this.#commandOf(target);
    if (!isOurs && found === undefined) return refusal(400, "unknown cli target");
    const program = found === undefined ? null : programOf(found);
    return program ?? refusal(400, "native_id works only for cli: targets that run Claude Code or Codex");
  }

  async #commandOf(target: string): Promise<string | undefined> {
    const name = target.slice(CLI.length);
    return (await this.#parts.targets.cli()).find((one) => one.name === name)?.cmd;
  }

  /** The conversation as the program of the agent has kept it, or why there is only our log. */
  async #ownOrWhy(about: Pick<Source, "target" | "kind" | "sid">, entry: Entry): Promise<Reused | string> {
    const command = about.kind === "cli" ? await this.#commandOf(about.target) : "";
    if (command === undefined) return "the target is not in cli-targets.json any more";
    const [program, id] = [programOf(command), conversationId(textIn(entry, "session") ?? "")];
    if (about.kind === "cli" && program !== null && id === null) return "the target keeps no conversation that has an id";
    if (program === null || id === null) return "paihuo cannot read the conversations of this target yet";
    try {
      return (await this.#original(about, program, id)) ?? "its own conversation is not there any more";
    } catch (error) {
      if (error instanceof UnreadableError) return `its own conversation cannot be read: ${error.message}`;
      throw error;
    }
  }

  /** Null if there is no conversation with this id. */
  async #original(about: Pick<Source, "target" | "kind" | "sid">, program: Program, id: string): Promise<Reused | null> {
    for (let left = TRIES; ; left -= 1) {
      const found = await findConversation(program, this.#parts.programs[program], id);
      if (found === null) return null;
      const source: Source = { ...about, native_id: id, url: null, node: null, path: found.path };
      try {
        return await this.#written(source, [found.stamp], () => this.#readOriginal(found));
      } catch (error) {
        if (!(error instanceof ShrunkError)) throw error;
        if (left <= 1) throw new UnreadableError(error.message, { cause: error });
      }
    }
  }

  async #readOriginal(found: Conversation): Promise<Read> {
    const gaps = new Gaps();
    const turns = new SpokenTurns(gaps);
    await found.read(turns, gaps);
    const reason = gaps.reason();
    if (turns.count === 0) throw new UnreadableError(["there is no message in it", reason].filter(Boolean).join("; "));
    return { coverage: reason === null ? "full" : "partial", reason, turns: turns.written(), files: [] };
  }

  async #latest(
    about: Pick<Source, "target" | "kind"> & { readonly sid: string },
    entry: Entry,
    isRunning: boolean,
    why: string,
  ): Promise<Reused> {
    const { logs } = this.#parts;
    const path = logs.output(about.sid);
    const source: Source = { ...about, native_id: null, url: null, node: null, path };
    const files = filesOf(entry);
    const state = [await stampOf(path), textIn(entry, "preview"), why, String(isRunning), ...files];
    return this.#written(source, state, async () => {
      const gaps = new Gaps();
      const turns = new SpokenTurns(gaps);
      gaps.note(why);
      await orUnreadable(() => readLatestTurn(about.sid, entry, logs, isRunning, turns, gaps));
      const reason = `this is only its latest turn, from the log of paihuo: ${gaps.reason()}`;
      return { coverage: "latest-turn", reason, turns: turns.written(), files };
    });
  }

  /** The file for this state of a source: the one that is there, or a new one. */
  async #written(source: Source, state: readonly (string | null)[], read: () => Promise<Read>): Promise<Reused> {
    const { handoffs, clock } = this.#parts;
    const conversation = [FORMAT, source.target, source.sid, source.native_id, source.path];
    const [id, key] = [handoffId(source.sid, conversation, state), JSON.stringify(conversation)];
    const find = async (): Promise<Reused | null> => {
      const [latest, file] = this.#same.get(key) ?? [];
      const found = await handoffs.find(latest === id && file !== undefined ? file : id, clock.date());
      return found && { ...found, reused: true };
    };
    return (await find()) ?? this.#queue.run("read", async () => {
      const meanwhile = await find(); // Somebody else may have asked for the same.
      if (meanwhile !== null) return meanwhile;
      const { coverage, reason, turns, files } = await read();
      const head = { id, source, coverage, reason, extracted_at: utcStamp(clock.date()) };
      const kept = await handoffs.keep(head, turns, files, clock.date());
      this.#same.set(key, [id, kept.id]);
      return { ...kept, reused: kept.id !== id };
    });
  }
}

/** The answer to all that can go wrong with a source. What goes wrong with our own files is an error. */
async function answered(work: () => Promise<Reused | null>): Promise<Answer> {
  try {
    const found = await work();
    return found === null ? refusal(404, "conversation not found") : { status: 200, body: found };
  } catch (error) {
    if (!(error instanceof UnreadableError)) throw error;
    return refusal(502, `conversation cannot be read: ${error.message}`);
  }
}

type Reused = Written & { readonly reused: boolean };

interface Read {
  readonly coverage: Coverage;
  readonly reason: string | null;
  readonly turns: readonly string[];
  readonly files: readonly string[];
}
