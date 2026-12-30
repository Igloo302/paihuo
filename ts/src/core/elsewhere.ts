/** The conclusion of a turn that is over, from whoever has run it: paihuo has nothing of it but the sid. */

import { pause } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { firstCharacters, oneLine } from "../os/text.ts";
import { WORDS_MAX } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { frozen } from "./frozen.ts";
import { conclusionIn } from "./summary.ts";

/** So long somebody who has failed is asked again. */
export const FETCH_MS = 10_000;
const AGAIN_MS = 1000;

/** What it adds to the row of the session. With an `error`, nobody knows how the turn has ended. */
export interface Fetched {
  readonly result: string;
  readonly error?: string;
  readonly stderr?: string;
}

/**
 * `ask` gives the answer of a `show` for the conclusion only. Whoever is asked may be restarting
 * just now, so after an error it is asked again until the time `until`, or until one of `ends`.
 */
export async function fetchConclusion(ask: () => Promise<Answer>, clock: Clock, until: number, ends: readonly AbortSignal[]): Promise<Fetched> {
  for (;;) {
    const { status, body } = await ask();
    // A command that has failed is a 200 as well.
    if (status === 200 && (body["found"] === true || !body["exit_code"])) {
      // A copy, for a batch keeps it for long, and it was cut out of all that the agent has said.
      return { result: String(frozen(conclusionIn(String(body["result"] ?? "")))) };
    }
    if (clock.now() + AGAIN_MS >= until) return lost(body);
    await pause(clock, AGAIN_MS, ends);
    if (ends.some(({ aborted }) => aborted)) return lost(body);
  }
}

function lost({ error, stderr }: Answer["body"]): Fetched {
  const why = oneLine(String(error ?? "")) || "show failed";
  const words = `the turn is over, but its conclusion could not be fetched: wait again, or use show with extract=result (${why})`;
  return { result: "", error: words, ...(stderr ? { stderr: firstCharacters(String(stderr), WORDS_MAX) } : {}) };
}
