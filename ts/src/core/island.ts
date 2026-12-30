/**
 * What goes to Vibe Island, and what comes back.
 *
 * Its sessions are its own. paihuo knows only which of them it has begun, and everything else has
 * to be asked for each time. So whatever is wrong with Vibe Island is told in the answer, next to
 * what paihuo has itself.
 */

import { utcStamp } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { describeError, errorCode } from "../os/errors.ts";
import { isJsonList, isJsonObject, pythonJsonIn, writeJson } from "../os/json.ts";
import type { JsonValue, Writable } from "../os/json.ts";
import type { Queue } from "../os/queue.ts";
import { firstCharacters, strip } from "../os/text.ts";
import { WORDS_MAX, refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { fitted } from "./fitted.ts";
import { IslandHealth } from "./island-health.ts";
import type { IslandState } from "./island-health.ts";
import type { IslandCommand, Said } from "./island-program.ts";
import { resultIn, sessionsIn, sidIn, startWords, wordsFor } from "./island-words.ts";
import type { IslandQuestion, ListQuestion, Listed } from "./island-words.ts";
import { detailsOf, isOnNode, kindOf } from "./session.ts";
import type { Row } from "./session.ts";
import { LIMIT } from "./show.ts";
import type { Store } from "./store.ts";
import type { StartQuestion } from "./tasks.ts";

/** Items that a conclusion is looked for in. */
const LAST_ITEMS = 50;
const NOTHING = detailsOf(undefined);
const STOPPING = refusal(503, "paihuo is stopping");
export const HINT =
  "Vibe Island 没有打开，打开它就能用；其他目标不受影响。 / Vibe Island is not open. Open it to use its targets; all others work.";

/** All rows of its sessions, or why nobody knows them. */
export type Told = readonly JsonValue[] | Answer;

/** One question for all who wait. */
interface Question {
  /** By the clock. */
  readonly began: number;
  readonly told: Promise<Told>;
}

export class Island {
  readonly #command: IslandCommand;
  readonly #clock: Clock;
  readonly #health: IslandHealth;
  #question: Question | null = null;

  constructor(command: IslandCommand, clock: Clock) {
    this.#command = command;
    this.#clock = clock;
    this.#health = new IslandHealth(command, clock);
  }

  isThere(): Promise<boolean> {
    return this.#command.isThere();
  }

  /** For /health: its last state, which is not old. */
  state(): Promise<IslandState> {
    return this.#health.state();
  }

  end(): Promise<void> {
    return this.#command.end();
  }

  /** What its command says to these words. */
  async tell(words: readonly string[], seconds?: number): Promise<Answer> {
    const said = await this.#command.ask(words, seconds === undefined ? {} : { seconds });
    return said === null ? STOPPING : this.#passedOn(said);
  }

  answer(question: IslandQuestion): Promise<Answer> {
    const { words, seconds } = wordsFor(question);
    return this.tell(words, seconds);
  }

  /** Gives it a task. The session is one of ours from then on, if the answer says which one it is. */
  async start({ store, queue }: { readonly store: Store; readonly queue: Queue }, question: StartQuestion): Promise<Answer> {
    const said = await this.#command.ask(startWords(question));
    if (said === null) return STOPPING;
    const { status, body } = await this.#passedOn(said);
    const sid = said.exit === 0 ? sidIn(said.stdout) : null;
    if (sid === null) return { status, body };
    const { target, run } = question;
    try {
      await queue.run(sid, async () => {
        const before = store.get(sid);
        if (kindOf(before) !== null || isOnNode(before)) return; // It has the name of another one, and that one stays.
        await store.record(sid, "elsewhere", { target, run, at: utcStamp(this.#clock.date()) });
      });
    } catch (error) {
      if (errorCode(error) === "") throw error; // No fault of the disk but a mistake of ours.
      return { status, body: { ...body, registry_error: firstCharacters(describeError(error), WORDS_MAX) } };
    }
    return { status, body: { ...body, sid, ...(run === null ? {} : { run }) } };
  }

  /** The page of a session that `limit` and `offset` name. It can only give the newest items, so it gives a few more. */
  async show(sid: string, limit: number | null, offset: number): Promise<Answer> {
    const most = limit ?? (offset > 0 ? LIMIT : null);
    // Nobody has more items than that, and it may not read a longer number.
    const words = most === null ? [] : ["--limit", String(Math.min(most + offset, Number.MAX_SAFE_INTEGER))];
    const said = await this.#command.ask(["show", sid, ...words]);
    if (said === null) return STOPPING;
    const data = said.exit === 0 ? pythonJsonIn(said.stdout) : undefined;
    if (!isJsonObject(data)) return this.#passedOn(said, NOTHING);
    const items = data.get("items");
    const end = isJsonList(items) ? Math.max(items.length - offset, 0) : 0;
    const page = most !== null && isJsonList(items) ? new Map([...data, ["items", items.slice(Math.max(end - most, 0), end)]] as const) : data;
    return { status: 200, body: { exit_code: 0, stdout: fitted(page), stderr: said.stderr, ...NOTHING } };
  }

  async conclusion(sid: string): Promise<Answer> {
    const said = await this.#command.ask(["show", sid, "--limit", String(LAST_ITEMS)]);
    if (said === null) return STOPPING;
    const { exit, stderr, isLate } = said;
    const closed = exit === 0 ? {} : await this.#closed();
    if (isLate) {
      const none = { exit_code: exit, stdout: "", stderr, error: "timeout", found: false, result: "" };
      return { status: 504, body: { ...none, ...NOTHING, ...closed } };
    }
    const result = exit === 0 ? resultIn(said.stdout) : null;
    // If nobody can read it, that is not the same as a turn without a conclusion.
    const [code, words] = result === undefined ? [1, stderr || "failed to parse show"] : [exit, stderr];
    const found = { exit_code: code, found: typeof result === "string", result: result ?? "", stderr: words };
    return { status: 200, body: { ...found, ...NOTHING, ...closed } };
  }

  /** A list with its rows and ours. Ours are there in any case, unless the app is open and does not answer. */
  async list({ words, none, read }: ListQuestion, write: (rows: readonly Row[]) => Promise<{ readonly [name: string]: Writable }>): Promise<Answer> {
    const stdoutOf = async ({ rows, before, after }: Listed): Promise<string> => writeJson({ ...before, ...(await write(rows)), ...after });
    if (!(await this.isThere())) return { status: 200, body: { exit_code: 0, stdout: await stdoutOf(none), stderr: "", island: "missing" } };
    const said = await this.#command.ask(words);
    if (said === null) return STOPPING;
    const { exit, stdout, stderr, isLate } = said;
    const found = isLate ? null : read(stdout);
    const closed = found === null || exit !== 0 ? await this.#closed() : null;
    if (isLate && closed?.island === undefined) {
      return { status: 504, body: { exit_code: exit, stdout: firstCharacters(stdout, WORDS_MAX), stderr, error: "timeout" } };
    }
    const isOdd = found === null && !isLate && strip(stdout) !== "";
    const note = isOdd ? [stderr, `unexpected island output: ${stdout}`].filter(Boolean).join("\n") : stderr;
    const body = { exit_code: exit, stderr: firstCharacters(note, WORDS_MAX), stdout: await stdoutOf(found ?? none) };
    return { status: 200, body: closed === null ? body : { ...body, island: "error", ...closed } };
  }

  /**
   * What its sessions do, for those who wait. They share one question if they ask while it runs.
   * But it has to be younger than `since`, when somebody has begun to wait: he may come after a
   * /send, and an answer from before that would say that the turn is over.
   */
  async sessions(since: number): Promise<Told> {
    while (this.#question !== null && this.#question.began < since) await this.#question.told.catch(() => undefined);
    if (this.#question === null) {
      const told = this.#askForSessions().finally(() => (this.#question = null));
      this.#question = { began: this.#clock.now(), told };
    }
    return this.#question.told;
  }

  async #askForSessions(): Promise<Told> {
    const said = await this.#command.ask(["sessions"]);
    if (said === null) return STOPPING;
    const { exit, stdout, stderr, isLate } = said;
    if (isLate) return { status: 504, body: { error: "timeout", stderr, ...(await this.#closed()) } };
    const rows = exit === 0 ? sessionsIn(pythonJsonIn(stdout)) : null;
    if (rows !== null) return rows;
    const why = stderr || (exit === 0 ? "failed to parse sessions" : firstCharacters(stdout, WORDS_MAX));
    return { status: 502, body: { error: "sessions failed", stderr: why, ...(await this.#closed()) } };
  }

  /** Its words as they are, but no more of them than have a place. */
  async #passedOn({ exit, stdout, stderr, isLate }: Said, more: object = {}): Promise<Answer> {
    const text = firstCharacters(stdout, WORDS_MAX);
    const words = { exit_code: exit, stdout: text, stderr, ...(text.length < stdout.length ? { truncated: true } : {}) };
    const body = { ...words, ...more, ...(exit === 0 ? {} : await this.#closed()) };
    return isLate ? { status: 504, body: { ...body, error: "timeout" } } : { status: 200, body };
  }

  /** What goes with an answer after its command has failed. */
  async #closed(): Promise<{ readonly island?: "not_running"; readonly hint?: string }> {
    return (await this.#command.isAppClosed()) ? { island: "not_running", hint: HINT } : {};
  }
}
