/** One question to the paihuo on another machine. It is never repeated here: a task could run twice. */

import type { Clock } from "../os/clock.ts";
import { CONNECT_MS } from "../os/http-client.ts";
import type { Writable } from "../os/json.ts";
import { originOf, partsOf, quote } from "../os/url.ts";
import { FETCH_MS, MISSING_MS, PATIENCE_MS } from "./elsewhere.ts";
import { WRONG_KEY, answerIn, failed, noAnswer } from "./node-answers.ts";
import type { Told } from "./node-answers.ts";
import type { Node } from "./nodes.ts";
import { RemoteError, askRemote, tokenFor } from "./remote.ts";
import type { TokenParts } from "./remote.ts";

/** Whoever is asked with it uses only what is its own. */
const HOP = { "X-Paihuo-Hop": "1" };
/** Bytes of an answer. */
const ANSWER_MAX = 5_000_000;

/** How long things may take, in milliseconds. */
export interface Pace {
  /** For a list. */
  readonly listMs: number;
  /** For anything else but a wait. That is longer than a node waits for its own Vibe Island. */
  readonly callMs: number;
  /** One question of a wait. It is short, so that a connection that dies in silence costs little. */
  readonly waitMs: number;
  /** For the way of an answer, when the time of the caller is up. */
  readonly graceMs: number;
  /** Between two questions that are the same. */
  readonly retryMs: number;
  /** So long a node may not know a session that has just begun in its Vibe Island. */
  readonly missingMs: number;
  /** So long a node may fail before the task of a batch has failed. */
  readonly patienceMs: number;
  /** For the conclusion of a turn that is over. */
  readonly fetchMs: number;
}
export const PACE: Pace = { listMs: 5000, callMs: 90_000, waitMs: 25_000, graceMs: 3000, retryMs: 1000, missingMs: MISSING_MS, patienceMs: PATIENCE_MS, fetchMs: FETCH_MS };

export interface NodeQuestion {
  /** With the query. What the address in the config has comes before it. */
  readonly path: string;
  /** Goes out in a POST. */
  readonly body?: Writable;
  /** For all of it, and for the connection. */
  readonly limitMs: number;
  readonly connectMs?: number;
  /** For the reader of an error after the question has gone out: whether the node may have done something. */
  readonly notSure?: string;
  /** Ends it, because paihuo does or because nobody waits for it any more. */
  readonly signal?: AbortSignal;
}

export interface NodeParts extends TokenParts {
  readonly clock: Clock;
}

/** The answer of the node, or ours if it gave none that can be passed on. */
export async function askNode(parts: NodeParts, node: Node, { path, notSure = "", connectMs = CONNECT_MS, signal, ...question }: NodeQuestion): Promise<Told> {
  let [token, isOut]: [string | null, boolean] = [null, false];
  try {
    token = await tokenFor(node, parts);
    const place = { to: originOf(node.url), path: (partsOf(node.url)?.path ?? "").replace(/\/+$/, "") + path };
    isOut = true;
    const answer = await askRemote({ ...question, ...place, connectMs, token, most: ANSWER_MAX, more: HOP, ...(signal === undefined ? {} : { signal }) }, parts.clock);
    if (answer.status === 401) return failed(node, 502, WRONG_KEY, "", false);
    return { status: answer.status, said: answerIn(answer, token), isFromNode: true, again: false };
  } catch (error) {
    if (!(error instanceof RemoteError)) throw error;
    if (error.how !== "stopped") return noAnswer(node, error, isOut, notSure, token);
    // What has gone out may have been carried out.
    return notSure === "" ? failed(node, 503, "paihuo is stopping", "", false) : noAnswer(node, new RemoteError("paihuo is stopping", error), true, notSure, token);
  }
}

/** A query as Python writes it: the names and values in their order, without those that are null. */
export function queryOf(fields: Readonly<Record<string, string | number | null>>): string {
  return Object.entries(fields).filter(([, value]) => value !== null).map(([name, value]) => `${name}=${quote(String(value), " ").replaceAll(" ", "+")}`).join("&");
}
