/**
 * A session with a plugin that tells its author what goes on.
 *
 * All that talks to the plugin is the code of real sessions, so that a check cannot be wrong about
 * what paihuo does. Only the end is up to the check: it says how that went.
 */

import { spentSeconds, within } from "../os/clock.ts";
import { describeError } from "../os/errors.ts";
import { LimitedLog } from "../os/files.ts";
import { Float, isJsonObject, isTruthy, pythonJsonIn, pythonStr, writeJson } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { lastCharacters, oneLine, resultOf, strictText } from "../os/text.ts";
import type { AcpAgent, AcpHost } from "./acp-agent.ts";
import type { Job } from "./acp-jobs.ts";
import { isOnce } from "./acp-jobs.ts";
import { START_MS, filesFor, openNew, placeFor, startAgent } from "./acp-opening.ts";
import type { OpeningParts } from "./acp-opening.ts";
import { SaidText } from "./acp-said.ts";
import type { FileTaker } from "./acp-said.ts";
import { askForTurn, cancelTurn, endOf } from "./acp-turn.ts";
import { CUT_SHORT, DEPTH_MAX, LateError } from "./acp-words.ts";
import type { CheckReport, Mark } from "./check-report.ts";
import { shown } from "./manifest.ts";

const SID = "acp-check";
/** All that a session keeps, so that no value of a variable in it is cut in two. */
const ERRORS_MAX = 2_000_000;
/** Characters of it that are shown. */
const LAST_MAX = 2000;
const LEAVE_MS = 5000;
const ENDS: readonly JsonValue[] = ["end_turn", "cancelled", ...CUT_SHORT];
const NOT_LISTED =
  'plugin.json needs "files": true, and the file has to be in _meta.paihuo.files; for the address and the limits ' +
  'see "Handing back files" in docs/plugins.md';

export interface CheckedParts extends OpeningParts {
  readonly report: CheckReport;
}

/** Starts a plugin in a folder, talks to it as paihuo does, and ends it. */
export async function tryPlugin(parts: CheckedParts, job: Job, prompt: string | null, ending: AbortSignal): Promise<void> {
  const { report, clock } = parts;
  const session = new CheckedSession(parts, job);
  const talk = session.talk(prompt).then(() => null, (error: unknown) => ({ error }));
  const cut = new Promise<"cut">((resolve) => {
    if (ending.aborted) resolve("cut");
    ending.addEventListener("abort", () => resolve("cut"), { once: true });
  });
  const came = await Promise.race([cut, talk]);
  if (came === "cut") {
    session.cutOff();
    report.say("FAIL", "the check was ended before it was done");
  } else if (came !== null) report.say("FAIL", `it did not get ready: ${await session.whyNot(came.error)}`);
  const { how, errors } = await session.end();
  await within(clock, LEAVE_MS, talk); // Else it could still write into the folder.
  const last = lastCharacters(report.withoutSecrets(errors), LAST_MAX);
  if (last !== "") report.say("note", `it wrote to stderr, which paihuo keeps in logs/:\n${last}`);
  if (came !== null) return;
  if (session.strays > 0) report.say("note", `${session.strays} lines on stdout were no messages; notes for people go to stderr`);
  if (how === "forced") report.say("FAIL", "it went on after SIGTERM, so that paihuo had to kill it");
  else if (how === "asked") report.say("ok", "the process ended when it was told to stop");
  else if (prompt === null) report.say("FAIL", "it ended by itself before it was given a task");
}

interface Ended {
  /** What it took. "none": it was never there. */
  readonly how: "itself" | "asked" | "forced" | "none";
  readonly errors: string;
}

class CheckedSession {
  readonly #parts: CheckedParts;
  readonly #job: Job;
  readonly #said: SaidText;
  #started: Promise<AcpAgent> | null = null;
  #isCutOff = false;
  #strays = 0;

  constructor(parts: CheckedParts, job: Job) {
    this.#parts = parts;
    this.#job = job;
    this.#said = new SaidText(new LimitedLog(parts.logs.output(SID)), this.#files(filesFor(parts, SID, job)));
  }

  /** How many lines of its output were no messages. */
  get strays(): number {
    return this.#strays;
  }

  /** What happens from now on is no fault of the plugin, and nobody is told of it. */
  cutOff(): void {
    this.#isCutOff = true;
  }

  /** Everything before the end of the plugin. It fails if there cannot be a turn. */
  async talk(prompt: string | null): Promise<void> {
    this.#started = startAgent(this.#parts, SID, this.#job, this.#host(), () => this.#isCutOff);
    const agent = await this.#started;
    await agent.introduce(START_MS);
    const conversation = await openNew(agent, placeFor(this.#job, this.#parts.logs.files(SID)));
    if (prompt !== null) await this.#turn(agent, conversation, prompt);
  }

  /** The words for an error that talk() has failed with. */
  async whyNot(error: unknown): Promise<string> {
    const agent = await this.#agent();
    const words = (await agent?.describe(error, false)) ?? describeError(error);
    return error instanceof LateError ? `${words}; an answer is one line of JSON, and it has to be flushed` : words;
  }

  /** Ends the plugin. */
  async end(): Promise<Ended> {
    const agent = await this.#agent();
    if (agent === null) return { how: "none", errors: "" };
    const wasOver = agent.hasExited;
    const how = await agent.kill();
    const isForced = how === "forced" || how === "stuck";
    return { how: wasOver ? "itself" : isForced ? "forced" : "asked", errors: agent.errors };
  }

  async #agent(): Promise<AcpAgent | null> {
    return (await this.#started?.catch(() => null)) ?? null;
  }

  #say(mark: Mark, text: string): void {
    if (!this.#isCutOff) this.#parts.report.say(mark, text);
  }

  #host(): AcpHost {
    return {
      hear: (update) => this.#said.hear(update),
      flush: () => this.#said.flush(),
      permission: () => this.#job.target.permission,
      witness: {
        line: (line) => void (this.#strays += isStray(line) ? 1 : 0),
        asked: (method) => this.#noteQuestion(oneLine(pythonStr(method))),
        answered: (method, answer) => this.#say("ok", `${method}: ${writeJson(answer)}`),
        errorsMax: ERRORS_MAX,
      },
    };
  }

  #noteQuestion(method: string): void {
    if (method === "session/request_permission") this.#say("note", "it asks for a permission; the check gives none");
    else this.#say("note", `it asks for ${method}, which paihuo does not offer`);
  }

  /** Tells of each file. `files` is null if the manifest does not say that there are any. */
  #files(files: FileTaker | null): FileTaker {
    return {
      get paths() {
        return files?.paths ?? [];
      },
      end: () => files?.end(),
      take: async (link) => {
        const isListed = (await files?.take(link)) ?? false;
        const uri = link.get("uri") ?? null;
        const words = isTruthy(uri) ? oneLine(pythonStr(uri)) : "";
        if (isListed) this.#say("ok", `file: ${words}`);
        else this.#say("FAIL", `${words}: ${NOT_LISTED}`);
        return isListed;
      },
    };
  }

  /** One turn, as after /start. */
  async #turn(agent: AcpAgent, conversation: string, text: string): Promise<void> {
    const { clock, logs } = this.#parts;
    const began = clock.now();
    let [answer, spent]: [JsonValue, number] = [null, 0];
    const asked = askForTurn(agent, clock, this.#said, { conversation, text, timeout: this.#job.target.timeout });
    const result = asked.result.then((found) => (answer = found)).finally(() => (spent = clock.now() - began));
    const { fields, isLost } = await endOf(logs, SID, this.#said, result, (error) => agent.describe(error, false));
    if (isLost) await cancelTurn(agent, clock, conversation, asked.answer);
    const said = await logs.read(SID);
    if (said !== "") this.#say("text", said);
    const conclusion = pythonStr(fields["result"] ?? null);
    if (fields["activity"] === "failed") return this.#say("FAIL", `the turn failed: ${conclusion.slice("FAIL ".length)}`);
    this.#tellOfEnd(answer, spent, said, conclusion);
    if (!isOnce(this.#job) && (await agent.untilExit())) this.#say("FAIL", "it ended after the turn; then multi_turn has to be false");
  }

  #tellOfEnd(answer: JsonValue, spent: number, said: string, conclusion: string): void {
    const reason = isJsonObject(answer) ? (answer.get("stopReason") ?? null) : null;
    this.#say("ok", `the turn ended with ${shown(reason)} after ${writeJson(new Float(spentSeconds(spent)))} s`);
    if (!ENDS.includes(reason)) this.#say("FAIL", "the answer to session/prompt needs a stopReason, mostly end_turn");
    const isCutShort = CUT_SHORT.includes(reason);
    if (said === "" && !isCutShort) this.#say("FAIL", "no text came: send it in session/update before that answer");
    const found = resultOf(said);
    if (found !== null) this.#say("ok", `RESULT: ${found}`);
    else if (isCutShort) this.#say("note", `no RESULT: line, so the result is "${conclusion}"`);
    else this.#say("note", 'no RESULT: line; a task with "report": true asks for one');
  }
}

/** Whether a line is neither blank nor a message. paihuo itself takes one with broken characters; its author should know. */
function isStray(line: Buffer): boolean {
  if (!/[^\t-\r ]/.test(line.toString("latin1"))) return false;
  const text = strictText(line);
  return text === null || !isJsonObject(pythonJsonIn(text, DEPTH_MAX));
}
