/** One turn of an agent: its prompt, the limits for the answer, and what has come of it. */

import { spentSeconds, within } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { Float } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { WRITE_MS } from "../os/process.ts";
import { firstCharacters, oneLine } from "../os/text.ts";
import type { AcpAgent } from "./acp-agent.ts";
import type { SaidText } from "./acp-said.ts";
import { AcpError, endOfTurn } from "./acp-words.ts";
import { WORDS_MAX } from "./answer.ts";
import { conclusionOf } from "./conclusion.ts";
import { withFields } from "./frozen.ts";
import type { Fields } from "./frozen.ts";
import { withInbound } from "./inbound.ts";
import type { Logs } from "./logs.ts";
import type { Store } from "./store.ts";

const SILENCE_MS = 120_000;
/** So long an agent has to end its turn when it is asked to. */
const CANCEL_MS = 3000;

export interface TurnParts {
  readonly store: Store;
  readonly logs: Logs;
  readonly clock: Clock;
  readonly say: (line: string) => void;
}

export interface Prompt {
  /** The id of the conversation. */
  readonly conversation: string;
  readonly text: string;
  /** Seconds for all of it. */
  readonly timeout: number;
  readonly told?: Fields;
}

export interface Asked {
  /** What the agent answers, also if that comes too late. */
  readonly answer: Promise<JsonValue>;
  /** The same, or why nobody waits for it any more: it has taken too long, or too long nothing has come. */
  readonly result: Promise<JsonValue>;
}

export function askForTurn(agent: AcpAgent, clock: Clock, said: SaidText, { conversation, text, timeout, told = {} }: Prompt): Asked {
  const { passed, callOff } = limitsOf(agent, clock, said, timeout);
  const meta = Object.keys(told).length > 0 ? { _meta: { paihuo: told } } : {};
  const params = { sessionId: conversation, prompt: [{ type: "text", text }], ...meta };
  const { sent, answer } = agent.ask("session/prompt", params, Math.min(WRITE_MS, timeout * 1000), () => said.hold());
  // As long as it has not read the prompt, that is what is wrong.
  const result = sent.then(() => Promise.race([answer, passed])).finally(callOff);
  return { answer, result };
}

function limitsOf(agent: AcpAgent, clock: Clock, said: SaidText, seconds: number) {
  const { promise: passed, reject } = Promise.withResolvers<never>();
  passed.catch(() => undefined); // The turn may be over before anybody looks at it.
  const callOffEnd = clock.after(seconds * 1000, () => reject(new Error(`acp turn hard timeout after ${seconds}s`)));
  const look = (): void => {
    const left = agent.heardAt + SILENCE_MS - clock.now();
    // Whatever ends a tool is something that it says, and from then on all of the time counts anew.
    if (left > 0 || said.hasOpenTool) callOffLook = clock.after(left > 0 ? left : SILENCE_MS, look);
    else reject(new Error("acp turn silence timeout"));
  };
  let callOffLook = clock.after(SILENCE_MS, look); // Not before: how long it was silent until now does not count.
  const callOff = (): void => {
    callOffEnd();
    callOffLook();
  };
  return { passed, callOff };
}

/** Asks the agent to end its turn, and gives it a moment for that. `answer` is null if it has none yet. */
export async function cancelTurn(agent: AcpAgent, clock: Clock, conversation: string, answer: Promise<JsonValue> | null): Promise<void> {
  agent.takeOver();
  if (answer === null || agent.hasExited) return;
  try {
    await agent.tell("session/cancel", { sessionId: conversation });
  } catch {
    return; // It does not read, or is gone.
  }
  await within(clock, CANCEL_MS, answer.catch(() => undefined));
}

/** What a turn has come to, as far as the agent has a say in it. */
export interface TurnEnd {
  readonly fields: Fields;
  /** Whether the agent is of no use any more. After an error that it has told itself, it is. */
  readonly isLost: boolean;
}

/** Waits for the answer to a prompt. It never fails: that is an end, too. `describe` has the words for an error. */
export async function endOf(
  logs: Logs,
  sid: string,
  said: SaidText,
  answer: Promise<JsonValue>,
  describe: (error: unknown) => Promise<string>,
): Promise<TurnEnd> {
  try {
    const found = await answer;
    said.end();
    return { fields: endOfTurn(found, await logs.read(sid)), isLost: false };
  } catch (error) {
    const isLost = !(error instanceof AcpError);
    const words = isLost ? oneLine(await describe(error)) : error.message;
    const fields = { activity: "failed", result: `FAIL ${firstCharacters(words, WORDS_MAX)}` };
    return { fields: isLost ? { ...fields, expired: true } : fields, isLost };
  }
}

/** What the entry of a session has to say about it: with its time, the conclusion that the agent has given, and its files. */
export async function recordOf(parts: TurnParts, sid: string, fields: Fields, more: Fields, files: readonly string[]): Promise<Fields> {
  const { store, logs, clock, say } = parts;
  const spent = new Float(spentSeconds(store.spent(sid) ?? 0));
  const all = { ...fields, duration_sec: spent, ...more };
  const result = await conclusionOf(sid, withFields(undefined, all), logs, say);
  const settled = { result: typeof result === "string" ? result.toWellFormed() : result, settled: true, files, attention: "" };
  return withInbound(sid, store.get(sid), { ...all, ...settled }, logs, clock);
}
