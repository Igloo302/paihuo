/**
 * One process that speaks ACP: JSON-RPC in lines, over its input and output.
 *
 * It may say anything at any moment: half messages, answers to nothing, lines without an end. None
 * of that harms more than what is asked of it. It is read no faster than we can take it, and once
 * it has said what nobody can take, nobody listens any more.
 */

import { Pieces, within } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { describeError, errorCode, traceOf } from "../os/errors.ts";
import { JsonError, asNumber, isJsonList, isJsonObject, isTruthy, writeJson } from "../os/json.ts";
import type { JsonObject, JsonValue, Writable } from "../os/json.ts";
import { lockLog } from "../os/lock.ts";
import { OutputError, byLines } from "../os/output.ts";
import type { Reader } from "../os/output.ts";
import { InputError, WRITE_MS } from "../os/process.ts";
import type { Agent, Agents, HowEnded } from "../os/process.ts";
import { VERSION } from "../version.ts";
import { ACP_VERSION, AcpError, LateError, loginWords, messageIn, replyTo, versionProblem, waysIn } from "./acp-words.ts";
import type { Permission, Way } from "./acp-words.ts";
import { ErrorLog } from "./error-log.ts";

/** Bytes of one message. */
export const LINE_MAX = 16_000_000;
/** An agent that has closed its output gets so long to exit, and its last words to arrive. */
const EXIT_MS = 1000;
const CANCEL_WRITE_MS = 1000;
export const EXITED = "acp process exited";
const NOT_READING = "acp agent is not reading its input";
const NO_READER = "[Errno 32] Broken pipe";

export interface AcpCommand {
  readonly cmd: string;
  readonly args: readonly string[];
  readonly folder: string;
  readonly env: Readonly<Record<string, string | undefined>>;
  /** The path of the log for what it says on stderr. Its lock lasts as long as the agent, also if paihuo dies before it. */
  readonly errors: string;
}

export interface AcpAgentParts {
  readonly agents: Agents;
  readonly clock: Clock;
  readonly say: (line: string) => void;
}

/** Whoever has the agent, and wants to hear of it. */
export interface AcpHost {
  /** Takes the `update` of a session/update. What comes after it waits until that is done. */
  readonly hear: (update: JsonObject) => Promise<unknown> | undefined;
  /** Comes after each piece of output. If it fails, the agent has said what nobody can take. */
  readonly flush: () => void;
  /** What the agent may do now; null as long as nobody has asked it for anything. */
  readonly permission: () => Permission | null;
  readonly witness?: Witness;
}

/** For who checks an agent: what usually nobody wants to know. */
export interface Witness {
  /** Each line of its output, message or not. */
  readonly line: (line: Buffer) => void;
  /** It asks us for something, with this method. */
  readonly asked: (method: JsonValue) => void;
  /** It has answered a request. */
  readonly answered: (method: string, answer: JsonValue) => void;
  /** So many bytes of the end of its errors are kept. */
  readonly errorsMax: number;
}

/** Both may be left alone: nobody has to wait for them. */
export interface Question {
  /** Fails if the agent does not take it in time. */
  readonly sent: Promise<void>;
  /** Comes at any time, or fails: with an AcpError, or as soon as no answer can come any more. */
  readonly answer: Promise<JsonValue>;
}

export class AcpAgent {
  /** Settles when it says nothing more: its output has ended, or nobody can take it. */
  readonly gone: Promise<void>;
  readonly #clock: Clock;
  readonly #host: AcpHost;
  readonly #say: (line: string) => void;
  readonly #errors: ErrorLog;
  readonly #failed = Promise.withResolvers<void>();
  readonly #lines: Reader;
  readonly #pieces = new Pieces();
  /** Who waits for an answer, by the id of the question. */
  readonly #asked = new Map<number, (answer: JsonObject) => void>();
  readonly #agent: Agent;
  #questions = 0;
  #heardAt: number;
  #fault: string | null = null;
  #isGone = false;
  /** Undefined as long as it runs. */
  #code: number | null | undefined = undefined;
  #isOurs = false;
  #exit: number | null = null;
  #logins: readonly JsonValue[] = [];
  #ending: Promise<HowEnded> | null = null;

  /** Fails with the reason if it cannot start. */
  static async start(parts: AcpAgentParts, { cmd, args, folder, env, errors: path }: AcpCommand, host: AcpHost): Promise<AcpAgent> {
    const lock = await lockLog(path);
    if (lock === null) throw new Error("another program has locked the log of its errors");
    const errors = new ErrorLog(lock, parts.say, host.witness?.errorsMax);
    let agent: AcpAgent | null = null;
    const output: Reader = (piece) => (agent === null ? undefined : agent.#read(piece)); // It says nothing before it is there.
    const command = { command: cmd, args, folder, env, input: "open", output, errors: errors.read, holds: lock.fd } as const;
    const { agent: started, reason } = await parts.agents.start(command);
    if (started === null) {
      await errors.close();
      throw new Error(reason);
    }
    return (agent = new AcpAgent(started, errors, parts, host));
  }

  private constructor(started: Agent, errors: ErrorLog, { clock, say }: AcpAgentParts, host: AcpHost) {
    this.#agent = started;
    this.#errors = errors;
    this.#clock = clock;
    this.#say = say;
    this.#host = host;
    this.#heardAt = clock.now();
    this.#lines = byLines(LINE_MAX, (line) => this.#take(line));
    void started.exited.then((code) => (this.#code = code));
    this.gone = Promise.race([started.outputEnded, this.#failed.promise]).then(() => void (this.#isGone = true));
  }

  get isGone(): boolean {
    return this.#isGone;
  }

  /** Whether the process itself is over. Others of its group may still go on. */
  get hasExited(): boolean {
    return this.#code !== undefined;
  }

  /** The exit code, if it has ended by itself. One that we have ended, or are about to, has none. */
  get exit(): number | null {
    return this.#exit;
  }

  /** When it has said something the last time, by the clock. */
  get heardAt(): number {
    return this.#heardAt;
  }

  /** The first question. Returns how it can open an old conversation. */
  async introduce(ms: number): Promise<readonly Way[]> {
    const clientCapabilities = { fs: { readTextFile: false, writeTextFile: false }, terminal: false };
    const clientInfo = { name: "paihuo", version: VERSION };
    const info = await this.request("initialize", { protocolVersion: ACP_VERSION, clientCapabilities, clientInfo }, ms);
    const problem = versionProblem(info);
    if (problem !== null) throw new Error(problem);
    const logins = isJsonObject(info) ? info.get("authMethods") : null;
    this.#logins = isJsonList(logins) ? logins : [];
    return waysIn(info);
  }

  /** The result of a request. It fails with an AcpError, or if there is no answer in this time. */
  async request(method: string, params: Writable, ms: number): Promise<JsonValue> {
    const { sent, answer } = this.ask(method, params);
    await sent;
    const found = await within(this.#clock, ms, answer);
    if (found === undefined) throw new LateError(`${method} timed out`);
    this.#host.witness?.answered(method, found);
    return found;
  }

  /**
   * Asks without a limit for the answer, but with one for the time until the agent has read the
   * question. `answered` is called before anything is heard that comes after the answer.
   */
  ask(method: string, params: Writable, ms = WRITE_MS, answered = (): void => undefined): Question {
    const id = (this.#questions += 1);
    const { promise, resolve } = Promise.withResolvers<JsonObject>();
    this.#asked.set(id, (answer) => {
      answered();
      resolve(answer);
    });
    const none = this.gone.then(() => {
      throw new Error(this.#fault ?? EXITED);
    });
    const answer = Promise.race([promise, none]).then(resultIn).finally(() => this.#asked.delete(id));
    const sent = this.#send({ jsonrpc: "2.0", id, method, params }, ms);
    for (const each of [sent, answer]) each.catch(() => undefined); // For who does not wait for both.
    return { sent, answer };
  }

  /** Tells it something that has no answer. */
  async tell(method: string, params: Writable): Promise<void> {
    await this.#send({ jsonrpc: "2.0", method, params }, CANCEL_WRITE_MS);
  }

  /** The end of what it has said on stderr. */
  get errors(): string {
    return this.#errors.last();
  }

  /** The words for an error of this agent. If it is gone, with its exit code, and the end of its errors unless somebody tells them anyway. */
  async describe(error: unknown, withErrors = true): Promise<string> {
    if (error instanceof AcpError) return error.needsLogin ? loginWords(error, this.#logins) : error.message;
    const words = describeError(error);
    if (this.#fault !== null || !(this.#isGone || this.hasExited) || !(await this.untilExit())) return words;
    await within(this.#clock, EXIT_MS, this.#agent.ended); // Until its errors are read, too.
    const last = withErrors ? this.errors : "";
    return `${words} (exit code ${this.#code})${last === "" ? "" : `\n${last}`}`;
  }

  /** Lets an agent that is gone exit by itself, for its exit code. False if it does not in time. */
  async untilExit(): Promise<boolean> {
    await within(this.#clock, EXIT_MS, this.#agent.exited);
    return this.hasExited;
  }

  /** From here on we end it. It gets no permission any more, and its exit code says nothing about it. */
  takeOver(): void {
    if (!this.#isOurs) this.#exit = this.#code ?? null;
    this.#isOurs = true;
  }

  /** Ends it with all that it has started, and tells what that took. Twice is like once. */
  kill(): Promise<HowEnded> {
    this.takeOver();
    return (this.#ending ??= this.#end());
  }

  async #end(): Promise<HowEnded> {
    const how = await this.#agent.end();
    await within(this.#clock, EXIT_MS, this.#agent.ended);
    await this.#errors.close();
    return how;
  }

  async #read(piece: Buffer): Promise<void> {
    this.#heardAt = this.#clock.now();
    if (this.#fault !== null) return;
    try {
      try {
        await this.#lines(piece);
      } finally {
        this.#host.flush();
      }
    } catch (error) {
      const tooMuch = error instanceof OutputError ? `larger than ${LINE_MAX} bytes` : error instanceof JsonError ? error.message : null;
      if (tooMuch === null && errorCode(error) === "") this.#say(traceOf(error)); // It is not the disk but a mistake of ours.
      this.#fault = tooMuch === null ? `acp reader failed: ${describeError(error)}` : `acp message ${tooMuch}`;
      this.#failed.resolve();
    }
  }

  async #take(line: Buffer): Promise<void> {
    this.#host.witness?.line(line);
    const message = messageIn(line);
    if (message !== null) await this.#hear(message);
    if (this.#pieces.isLong) await this.#pieces.pause();
  }

  async #hear(message: JsonObject): Promise<void> {
    const reply = replyTo(message, this.#isOurs ? null : this.#host.permission());
    // Whoever waits for the agent notices if it is gone or does not read. Nothing more is read
    // until it has taken its answer, or one that only asks would fill our memory.
    const [method, id, params] = [message.get("method"), message.get("id"), message.get("params")];
    if (reply !== null) {
      this.#host.witness?.asked(method ?? null);
      return this.#write(reply, WRITE_MS).catch(() => undefined);
    }
    const update = method === "session/update" && isJsonObject(params) ? params.get("update") : null;
    if (isJsonObject(update)) await this.#host.hear(update);
    else if (!isTruthy(method)) this.#asked.get(id === true ? 1 : (asNumber(id) ?? 0))?.(message); // In Python, true is 1.
  }

  #write(message: Writable, ms: number): Promise<void> {
    return this.#agent.write(`${writeJson(message)}\n`, ms);
  }

  /** The same with the words for the user. */
  async #send(message: Writable, ms: number): Promise<void> {
    try {
      await this.#write(message, ms);
    } catch (error) {
      if (!(error instanceof InputError)) throw error;
      if (error.why === "stuck") throw new LateError(NOT_READING);
      // It has closed its input, mostly because it has just ended.
      await within(this.#clock, EXIT_MS, this.gone);
      throw new Error(this.#isGone ? (this.#fault ?? EXITED) : NO_READER);
    }
  }
}

function resultIn(message: JsonObject): JsonValue {
  if (message.has("error")) throw new AcpError(message.get("error") ?? null);
  return message.get("result") ?? null;
}
