/**
 * What is the same for all sessions that run elsewhere, on another machine or in Vibe Island: this
 * paihuo has nothing of them but their sids, and has to ask for everything else.
 */

import { sleep, unlessEnded, utcStamp } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { describeError, errorCode } from "../os/errors.ts";
import { isTruthy } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { textOf } from "../os/loose.ts";
import type { Queue } from "../os/queue.ts";
import { firstCharacters, oneLine } from "../os/text.ts";
import { STOPPING, WORDS_MAX } from "./answer.ts";
import type { Answer, Body } from "./answer.ts";
import { frozen } from "./frozen.ts";
import { isOnNode, kindOf } from "./session.ts";
import type { Store } from "./store.ts";
import { conclusionIn, statusOf } from "./summary.ts";
import type { WaitRow } from "./summary.ts";

/** So long somebody who has failed is asked again for a conclusion. */
export const FETCH_MS = 10_000;
/** So long he may give no good answer about the task of a batch. */
export const PATIENCE_MS = 30_000;
/** So long he may not know a session: Vibe Island may not list one at once that has just begun. */
export const MISSING_MS = 15_000;
const AGAIN_MS = 1000;
/** The last question has at least so long. */
const LEAST_MS = 1000;

/** What a conclusion adds to the row of its session. */
export interface Fetched {
  readonly result: string;
  /** Then nobody can say how the turn went. */
  readonly error?: string;
  readonly stderr?: string | undefined;
  /** Next to an error: whether another message has gone into the session. Then it is too late to ask once more. */
  readonly isLater?: () => boolean;
}

export interface FetchParts {
  /** Like /show with extract=result, in so many milliseconds. `again` tells whether another try may help. */
  readonly ask: (ms: number) => Promise<Answer & { readonly again?: boolean }>;
  /** Whether another message has gone into the session since the turn was over. */
  readonly isLater: () => boolean;
  readonly clock: Clock;
  /** By the clock. */
  readonly until: number;
  readonly ends: readonly AbortSignal[];
}

/**
 * The conclusion of a turn that is over. Whoever has it may be restarting just now, so after an
 * error he is asked again for a short time. A turn whose conclusion does not come must not count as
 * one that went well.
 */
export async function fetchConclusion({ ask, isLater, clock, until, ends }: FetchParts): Promise<Fetched> {
  const lost = ({ error, stderr }: Body): Fetched => {
    const why = oneLine(textOf(error as JsonValue | undefined)) || "show failed";
    const words = `the turn is over, but its conclusion could not be fetched: wait again, or use show with extract=result (${why})`;
    return { result: "", error: words, stderr: firstCharacters(textOf(stderr as JsonValue | undefined), WORDS_MAX) || undefined, isLater };
  };
  for (;;) {
    if (isLater()) return lost({ error: "another message has gone into the session" });
    const told = await unlessEnded(ends, ask(Math.max(LEAST_MS, until - clock.now())));
    if (told === undefined) return lost(STOPPING.body); // Or the one who wanted to know it has left.
    if (isLater()) continue; // Whatever he says may be said of the later turn.
    const { status, body, again = status === 200 || status >= 500 } = told;
    const [found, exit] = [body["found"], body["exit_code"]] as (JsonValue | undefined)[];
    // Vibe Island may have failed, and that is a 200 as well.
    if (status === 200 && (isTruthy(found) || !isTruthy(exit))) {
      // A copy, for a batch keeps it for long, and it was cut out of all that the agent has said.
      return { result: String(frozen(conclusionIn(body["result"] as JsonValue | undefined))) };
    }
    if (!again || clock.now() + AGAIN_MS >= until) return lost(body);
    await sleep(clock, AGAIN_MS, ...ends);
    if (ends.some(({ aborted }) => aborted)) return lost(body);
  }
}

/** The row of a session with what has come of that. */
export function concluded(row: WaitRow, { isLater: _isLater, ...fetched }: Fetched): WaitRow {
  const all = { ...row, ...fetched };
  return { ...all, status: statusOf(row["activity"] ?? null, fetched.result, textOf(all["error"])) };
}

/** The task of a batch from the moment when it has begun. */
export interface FarTurn {
  /** By the clock. */
  readonly began: number;
  /** Seconds; null for none. */
  readonly limit: number | null;
  /** Aborted when nobody follows it any more. */
  readonly ending: AbortSignal;
  /** Told with each good answer what the session needs from the user, as it stands there. */
  readonly needs: (attention: JsonValue | undefined) => void;
}

/** How it has ended. "late": its time is up, and somebody has to stop it. */
export type TurnEnd =
  | { readonly how: "over"; readonly said: JsonObject; readonly fetched: Fetched }
  | { readonly how: "failed"; readonly why: string; readonly stderr?: string; readonly activity?: string }
  | { readonly how: "late" | "ended" };

export interface RecordParts {
  readonly store: Store;
  readonly queue: Queue;
  readonly clock: Clock;
}

/**
 * The answer to a /start that has begun this session. From now on it is one of ours. If the disk
 * does not take that, it runs all the same, and the answer says so.
 */
export async function recorded({ store, queue, clock }: RecordParts, sid: string, fields: { readonly target: string; readonly run: string | null; readonly node?: string }, body: Body): Promise<Body> {
  const { target, run, ...more } = fields;
  try {
    await queue.run(sid, async () => {
      const before = store.get(sid);
      // Vibe Island may give a name that another one has. That one stays.
      if (kindOf(before) !== null || (isOnNode(before) && more.node === undefined)) return;
      await store.record(sid, "elsewhere", { target, run, at: utcStamp(clock.date()), ...more });
    });
  } catch (error) {
    if (errorCode(error) === "") throw error; // No fault of the disk but a mistake of ours.
    return { ...body, registry_error: firstCharacters(describeError(error), WORDS_MAX) };
  }
  return { ...body, sid, ...(run === null ? {} : { run }) };
}
