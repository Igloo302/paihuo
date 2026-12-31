/**
 * The sessions with cli: targets: a new command for every turn, such as `claude -p` or `codex exec`.
 *
 * A turn first takes its place, then its entry goes to the disk, and only then its command starts:
 * a crash at any moment leaves a session that knows what has happened.
 */

import { utcStamp, within } from "../os/clock.ts";
import { traceOf } from "../os/errors.ts";
import { isTruthy, pythonStr, writeJson } from "../os/json.ts";
import { isLocked } from "../os/lock.ts";
import type { Queue } from "../os/queue.ts";
import { runInTerminal } from "../os/terminal.ts";
import { firstCharacters, strip } from "../os/text.ts";
import { agentVariables } from "./agent-variables.ts";
import { STOPPING, refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { runCommand } from "./cli-run.ts";
import type { Command, RunParts } from "./cli-run.ts";
import { PREVIEW_MAX, argumentsOf, sessionIdIn } from "./cli-words.ts";
import type { Folders } from "./folders.ts";
import type { Entry } from "./frozen.ts";
import { afterMistake, inboundField, inboundTurns, recordNextTurn, withInbound } from "./inbound.ts";
import type { Context } from "./inbound.ts";
import type { Line } from "./places.ts";
import { isKind } from "./session.ts";
import type { CliTarget } from "./targets.ts";
import type { Turn, Turns } from "./turns.ts";

export const STAYS = "the conversation stays: send continues it";
export const RUNS_ON = "the command still runs since before paihuo restarted; it cannot be stopped here";
export const OPENED = "opened in the app of the agent: go on there";
export const OPEN_SEC = 20;
const STOP_OPEN_SEC = 2; // Matches A2A_LAST_ANSWER_SEC in paihuo.py.
export const DONE = { exit_code: 0, stdout: "", stderr: "" };

export interface CliParts extends RunParts {
  readonly folders: Folders;
  readonly turns: Turns;
  /** In which everything that needs a session for itself waits for its turn. */
  readonly queue: Queue;
}

/** A new session. `name` is that of the target without "cli:", and `run` a label or null. */
export interface NewTask {
  readonly name: string;
  readonly text: string;
  readonly run: string | null;
  readonly folder: string | null;
  /** If an A2A client gives it. */
  readonly inbound?: Context;
}

/** What a new task needs before it can have a place. */
interface Ready {
  readonly target: CliTarget;
  readonly folder: string;
}

export class Cli {
  readonly #parts: CliParts;
  /** Sessions whose `open` command is running. */
  readonly #opening = new Set<string>();
  readonly #stopping = new AbortController();
  #openingIdle: (() => void) | null = null;

  constructor(parts: CliParts) {
    this.#parts = parts;
  }

  /**
   * Answers as soon as the session is on the disk. Whether its command can start shows in the
   * session. If there is no place for it, it is refused, or with `line` waits there for one.
   */
  async start(task: NewTask, line: Line | null = null): Promise<Answer> {
    const { store, turns, queue, clock } = this.#parts;
    const { name, text, run, inbound } = task;
    const sid = `cli-${crypto.randomUUID()}`;
    let ready = await this.#checked(task); // What is wrong with it shows at once.
    if ("status" in ready) return ready;
    const { turn, refusal: full } = await turns.take(sid, line);
    if (turn === null) return full;
    if (line !== null) ready = await this.#recorded(turn, () => this.#checked(task)); // It may not be so any more.
    if ("status" in ready) {
      this.#giveUp(turn);
      return ready;
    }
    const { target, folder } = ready;
    const { conversation, extract } = target;
    // The id of the conversation. If the agent makes it, it is empty until the output says it.
    const session = conversation !== null && conversation.idPath === null ? crypto.randomUUID() : "";
    const entry = {
      ...{ target: `cli:${name}`, run, at: utcStamp(clock.date()), kind: "cli", folder },
      ...{ activity: "processing", result: "", preview: firstCharacters(text, PREVIEW_MAX), expired: false, extract },
      ...{ ...(conversation === null ? {} : { session }), ...(inbound === undefined ? {} : { inbound: inboundField(inbound, clock) }) },
    };
    // In the queue too: somebody may see it in the list and stop it before we have answered.
    await this.#recorded(turn, () => queue.run(sid, () => store.record(sid, "begin", entry)));
    const args = argumentsOf(target, "first", session, text);
    void this.#run(turn, { target, args, folder, isFirst: conversation !== null });
    const body = { ...DONE, stdout: writeJson({ sid }), sid };
    return { status: 200, body: run === null ? body : { ...body, run } };
  }

  /** The target and the folder of a new task as they are now, or why it cannot begin. */
  async #checked({ name, folder: named }: NewTask): Promise<Ready | Answer> {
    const target = await this.#parts.targets.cliTarget(name);
    if (target === undefined) return refusal(400, "unknown cli target");
    const { folder, refusal: refused } = await this.#parts.folders.forTask(named);
    return refused === null ? { target, folder } : refused;
  }

  /** The next turn of a session. A refusal leaves all of the last one as it was. */
  async send(sid: string, text: string): Promise<Answer> {
    const { store, turns, queue } = this.#parts;
    const target = await this.#targetOf(store.get(sid));
    if (target === undefined || target.conversation === null) return refusal(400, "cli session cannot send");
    if (this.#opening.has(sid)) return refusal(409, "cli turn in progress");
    const { turn, refusal: full } = await turns.take(sid);
    if (turn === null) return full;
    const next = await this.#recorded(turn, () => queue.run(sid, () => this.#begin(sid, target, text)));
    if ("status" in next) {
      this.#giveUp(turn);
      return next;
    }
    void this.#run(turn, next);
    return { status: 200, body: { ...DONE, sid } };
  }

  /** Shows the conversation in the app of the agent. From then on send is refused. */
  async open(sid: string): Promise<Answer> {
    const { store, turns, queue } = this.#parts;
    const target = await this.#targetOf(store.get(sid));
    if (target === undefined || target.conversation === null || target.conversation.open.length === 0) {
      return refusal(400, "cli target has no open");
    }
    if (turns.get(sid) !== undefined || this.#opening.has(sid)) return refusal(409, "cli turn in progress");
    if (turns.isClosed || this.#stopping.signal.aborted) return STOPPING;
    this.#opening.add(sid);
    try {
      return await queue.run(sid, () => this.#openInQueue(sid, target));
    } finally {
      this.#opening.delete(sid);
      if (this.#opening.size === 0) this.#openingIdle?.();
    }
  }

  /** Signals in-flight `open` commands to end soon and waits for them to finish updating the store. */
  async stopOpening(): Promise<void> {
    this.#stopping.abort();
    if (this.#opening.size === 0) return;
    const { promise, resolve } = Promise.withResolvers<void>();
    this.#openingIdle = resolve;
    await within(this.#parts.clock, (STOP_OPEN_SEC + 5) * 1000, promise);
    if (this.#openingIdle === resolve) this.#openingIdle = null;
  }

  /** Ends the turn, if one runs. The conversation stays. */
  async stop(sid: string): Promise<Answer> {
    const { store, queue } = this.#parts;
    let hasEnded = await this.end(sid);
    if (!hasEnded) {
      await queue.run(sid, () => this.#settle(sid));
      hasEnded = await this.end(sid); // A /send may have been faster than that.
    }
    const entry = store.get(sid);
    if (!hasEnded && (await this.runsOn(sid, entry))) return refusal(409, RUNS_ON);
    const target = await this.#targetOf(entry);
    const goesOn =
      target !== undefined &&
      (await this.#conversationOf(sid, entry, target)) !== null &&
      !isTruthy(entry?.get("opened"));
    return { status: 200, body: goesOn ? { ...DONE, note: STAYS } : DONE };
  }

  /** Whether a turn of this session runs here, or is about to. */
  runs(sid: string): boolean {
    return this.#parts.turns.get(sid) !== undefined;
  }

  /** Ends the turn of a session, and waits until that is recorded. False if none runs. */
  async end(sid: string): Promise<boolean> {
    const turn = this.#parts.turns.get(sid);
    await turn?.stop("");
    return turn !== undefined;
  }

  /**
   * Whether a command that an earlier paihuo has started is still there: it has the lock of the
   * log. For one that cannot go on with its conversation nobody asks, as in the Python version.
   */
  async runsOn(sid: string, entry: Entry | undefined): Promise<boolean> {
    if (!isKind(entry, "cli") || (await this.#targetOf(entry))?.conversation == null) return false;
    return isLocked(this.#parts.logs.output(sid));
  }

  /** The target of a session as its file has it now, not as it was at the start. */
  async #targetOf(entry: Entry | undefined): Promise<CliTarget | undefined> {
    return this.#parts.targets.cliTarget(pythonStr(entry?.get("target") ?? null).slice("cli:".length));
  }

  /** The id with which a session goes on, or null if it cannot. */
  async #conversationOf(sid: string, entry: Entry | undefined, { conversation }: CliTarget): Promise<string | null> {
    if (conversation === null || isTruthy(entry?.get("archived"))) return null;
    let found: string | null = null;
    if (conversation.idPath !== null) {
      // From the log, so also after a turn that was cut off. The latest turn counts: an agent may
      // go on under another id.
      const { start, end } = await this.#parts.logs.readBoth(sid);
      found = await sessionIdIn(start, conversation.idPath);
      if (found === null && end !== start) found = await sessionIdIn(end, conversation.idPath);
    }
    const session = found ?? entry?.get("session");
    return typeof session === "string" && session !== "" ? session : null;
  }

  /** Waits for the disk. If that refuses the turn, its place is free again. */
  async #recorded<T>(turn: Turn, record: () => Promise<T>): Promise<T> {
    try {
      return await record();
    } catch (error) {
      this.#giveUp(turn);
      throw error;
    }
  }

  #giveUp(turn: Turn): void {
    this.#parts.turns.free(turn);
    turn.finish();
  }

  /** Records the next turn of a session, or says why there is none. */
  async #begin(sid: string, target: CliTarget, text: string): Promise<Command | Answer> {
    const { store, logs, folders } = this.#parts;
    if (await isLocked(logs.output(sid))) return refusal(409, "cli turn in progress");
    const session = await this.#conversationOf(sid, store.get(sid), target);
    if (session === null) return refusal(410, "cli session expired");
    const place = await folders.forNextTurn(store.get(sid)?.get("folder"));
    if (place.refusal !== null) return place.refusal;
    if (isTruthy(store.get(sid)?.get("opened"))) return refusal(410, OPENED);
    let entry = store.get(sid);
    if (entry === undefined || isTruthy(entry.get("removed"))) return refusal(404, "sid not found");
    // The log is about to get another name. After a crash nobody would look there for the id.
    if (inboundTurns(entry).length > 0 && entry.get("session") !== session) entry = (await store.record(sid, "progress", { session })) ?? entry;
    const fields = {
      ...{ session, activity: "processing", expired: false, result: "", settled: false },
      ...{ duration_sec: null, process_exit_code: null, files: [] },
      ...{ extract: target.extract, preview: firstCharacters(text, PREVIEW_MAX) },
    };
    await recordNextTurn(this.#parts, sid, entry, fields);
    // The old output is gone before anybody hears of the new turn.
    const fault = await logs.clear(sid).then(() => undefined, (error: unknown) => ({ error }));
    const args = argumentsOf(target, "later", session, text);
    return { target, args, folder: place.folder, isFirst: false, ...(fault === undefined ? {} : { fault }) };
  }

  /** Runs the `open` command for a session currently listed in `#opening`. */
  async #openInQueue(sid: string, target: CliTarget): Promise<Answer> {
    const { store, logs, folders } = this.#parts;
    if (await isLocked(logs.output(sid))) return refusal(409, "cli turn in progress");
    const session = await this.#conversationOf(sid, store.get(sid), target);
    if (session === null) return refusal(410, "cli session expired");
    const place = await folders.forNextTurn(store.get(sid)?.get("folder"));
    if (place.refusal !== null) return place.refusal;
    const entry = store.get(sid);
    if (entry === undefined || isTruthy(entry.get("removed"))) return refusal(404, "sid not found");
    const before = isTruthy(entry.get("opened"));
    // Mark first: if paihuo stops unexpectedly mid-command, the app may already have the conversation.
    await store.record(sid, "progress", { opened: true });
    const cmd = (target.conversation?.open ?? []).map((word) => word.replaceAll("{id}", () => session));
    const env = await agentVariables(this.#parts);
    const outcome = await runInTerminal(cmd, {
      cwd: place.folder,
      env,
      timeoutSec: OPEN_SEC,
      stopSec: STOP_OPEN_SEC,
      stopSignal: this.#stopping.signal,
    });
    if (outcome.kind === "timeout") {
      return { status: 504, body: { exit_code: 124, stdout: "", stderr: outcome.output, error: "timeout" } };
    }
    const code = outcome.kind === "exit" ? outcome.code : 127;
    let output = outcome.kind === "exit" ? outcome.output : `\`open\` in cli-targets.json cannot start: ${outcome.error}`;
    if (code !== 0 && strip(output) === "") {
      output = `\`open\` ended with exit code ${code} and said nothing`;
    }
    if (code !== 0 && !before) {
      await store.recordWithout(sid, "progress", ["opened"]);
    }
    return { status: 200, body: { exit_code: code, stdout: "", stderr: code !== 0 ? output : "" } };
  }

  /** For a session that has no turn to stop: it is over, whatever its entry says. */
  async #settle(sid: string): Promise<void> {
    const { store, logs, clock } = this.#parts;
    const entry = store.get(sid);
    if (entry === undefined || this.runs(sid)) return;
    const fields = { expired: true, ...(entry.get("activity") === "failed" ? {} : { activity: "done" }) };
    await store.record(sid, "stop", await withInbound(sid, entry, fields, logs, clock));
  }

  /** The whole turn. It never fails: whatever happens, the turn gets an end and its place is free again. */
  async #run(turn: Turn, command: Command): Promise<void> {
    const { store, logs, turns, clock, say } = this.#parts;
    const { sid } = turn;
    const number = store.turnOf(sid);
    try {
      const fields = await runCommand(this.#parts, turn, command);
      store.change(sid, "end", await withInbound(sid, store.get(sid), fields, logs, clock), number);
    } catch (error) {
      say(traceOf(error));
      store.change(sid, "end", afterMistake(store.get(sid), clock), number);
    }
    turns.free(turn);
    await store.saved().catch(() => undefined); // The writer has told why, and tries again.
    turn.finish();
  }
}
