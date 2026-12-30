/**
 * The conclusion of a turn that is over somewhere else. Whoever has it may be restarting just now,
 * so after an error it is asked again for a short time. A turn whose conclusion does not come must
 * not count as one that went well.
 */

import { sleep } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { isTruthy } from "../os/json.ts";
import type { JsonObject } from "../os/json.ts";
import { firstCharacters, oneLine } from "../os/text.ts";
import { WORDS_MAX } from "./answer.ts";
import { wordsIn } from "./node-answers.ts";
import type { Told } from "./node-answers.ts";
import { conclusionIn } from "./summary.ts";

const RETRY_MS = 1000;
/** The last question has at least so long. */
const LEAST_MS = 1000;

/** What it adds to the row of a session. With an `error`, nobody can say how the turn went. */
export type Fetched = { readonly result: string; readonly error?: string; readonly stderr?: string };

/** `ask` is like /show with extract=result, and has so many milliseconds for it. `end` is by the clock. */
export async function fetchConclusion(ask: (ms: number) => Promise<Told>, clock: Clock, end: number, signal: AbortSignal): Promise<Fetched> {
  for (;;) {
    const { status, said, isFromNode, again } = await ask(Math.max(LEAST_MS, end - clock.now()));
    // Vibe Island may have failed there, and that is a 200 as well.
    if (status === 200 && (isTruthy(said.get("found")) || !isTruthy(said.get("exit_code")))) return { result: conclusionIn(said.get("result")) };
    const mayHelp = isFromNode ? status === 200 || status >= 500 : again;
    if (!mayHelp || clock.now() + RETRY_MS >= end) return noConclusion(said);
    await sleep(clock, RETRY_MS, signal);
    if (signal.aborted) return noConclusion(said);
  }
}

function noConclusion(said: JsonObject): Fetched {
  const reason = oneLine(wordsIn(said.get("error"))) || "show failed";
  const error = `the turn is over, but its conclusion could not be fetched: wait again, or use show with extract=result (${reason})`;
  return { result: "", error, stderr: firstCharacters(wordsIn(said.get("stderr")), WORDS_MAX) };
}
