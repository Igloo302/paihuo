/**
 * Waits for turns on other machines. A node is asked again and again: each question waits there, so
 * the end of a turn is known here at once, and a connection that has died is noticed soon.
 */

import { sleep } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { CONNECT_MS } from "../os/http-client.ts";
import { isTruthy } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { isLocalSid } from "../os/text.ts";
import { failed } from "./node-answers.ts";
import type { Told } from "./node-answers.ts";
import { queryOf } from "./node-question.ts";
import type { NodeQuestion, Pace } from "./node-question.ts";
import type { Route } from "./nodes.ts";
import { NOT_FOUND, detailsOf } from "./session.ts";
import { MISSING, isRowOver } from "./summary.ts";
import type { WaitRow } from "./summary.ts";

const ALMOST_MS = 500;

export interface WaitMeans {
  readonly clock: Clock;
  readonly pace: Pace;
  readonly ask: (route: Route, question: NodeQuestion) => Promise<Told>;
}

/**
 * Asks a node until the time is up whether a session is over. It gives what comes of every question;
 * `again` is true if the turn goes on, or if another try may help. If only the last question gets no
 * answer, the node is slow, and what it said before counts. It ends early if `signal` is aborted.
 */
export async function* waits({ clock, pace, ask }: WaitMeans, route: Route, ms: number, signal: AbortSignal, onAttention = false): AsyncGenerator<Told> {
  const end = clock.now() + ms;
  let known: Told | null = null;
  while (!signal.aborted) {
    const asked = clock.now();
    const left = end - asked;
    const seconds = Math.max(1, Math.floor(Math.min(left, pace.waitMs) / 1000 + 0.5));
    const limitMs = Math.min(seconds * 1000 + CONNECT_MS, left + pace.graceMs);
    const connectMs = Math.min(limitMs, CONNECT_MS, Math.max(1000, left));
    const query = onAttention ? { sid: route.name, timeout: seconds, attention: 1 } : { sid: route.name, timeout: seconds };
    let told = meaningOf(route, await ask(route, { path: `/wait?${queryOf(query)}`, limitMs, connectMs, signal }));
    if (signal.aborted) return;
    if (told.status === 504 && told.again && known !== null && clock.now() >= end) told = { ...known, again: true };
    known = told.status === 200 ? told : null;
    yield told;
    if (told.status === 200 && end - clock.now() < ALMOST_MS) return;
    await sleep(clock, Math.max(0, Math.min(end, asked + pace.retryMs) - clock.now()), signal);
    if (clock.now() >= end) return;
  }
}

function meaningOf({ node }: Route, told: Told): Told {
  const { status, said } = told;
  if (status !== 200) return told;
  if (!said.has("activity")) return failed(node, 502, "invalid answer from node", "it does not say what the session does", false);
  return { ...told, again: said.get("timed_out") === true };
}

/** What a node says of a session, as it stands in a row. */
function rowOf(sid: string, activity: JsonValue, said: JsonObject): WaitRow {
  const [error, stderr] = [said.get("error"), said.get("stderr")];
  const { attention, waiting, ...numbers } = detailsOf(said);
  return { sid, activity, ...numbers, attention, waiting, error: isTruthy(error) ? error : undefined, stderr: isTruthy(stderr) ? stderr : undefined };
}

const NOTHING: JsonObject = new Map();

/** Several sessions on nodes, each with a row that changes until its turn is over. */
export class NodeWatch {
  readonly #means: WaitMeans;
  readonly #rows = new Map<string, WaitRow>();
  readonly #end: AbortController;
  readonly #wakes = new Set<() => void>();
  /** So many of them are asked about. */
  #open = 0;

  /** A session without a route is on a node that is gone. `end` is aborted by close(), so it has to belong to this watch alone. */
  readonly #onAttention: boolean;

  constructor(means: WaitMeans, sessions: ReadonlyMap<string, Route | null>, ms: number, end: AbortController, say: (error: unknown) => void, onAttention = false) {
    this.#onAttention = onAttention;
    this.#means = means;
    this.#end = end;
    for (const [sid, route] of sessions) {
      this.#rows.set(sid, rowOf(sid, null, new Map([["error", route === null ? "node is gone" : "no answer from node"]])));
      if (route === null) continue;
      this.#open += 1;
      void this.#follow(sid, route, ms).catch(say).finally(() => {
        this.#open -= 1;
        this.#wake();
      });
    }
  }

  /** What is known of a session at this moment. */
  row(sid: string): WaitRow {
    return this.#rows.get(sid) ?? rowOf(sid, null, NOTHING);
  }

  /** Whether an answer may still come. After the end of the time this is so only for a moment. */
  get isOpen(): boolean {
    return this.#open > 0;
  }

  /** Calls `wake` whenever a turn is over, or when nobody is asked about it any more. Returns a function that ends that. */
  on(wake: () => void): () => void {
    this.#wakes.add(wake);
    return () => void this.#wakes.delete(wake);
  }

  /** Nobody wants to know any more. */
  close(): void {
    this.#end.abort();
  }

  #wake(): void {
    for (const wake of this.#wakes) wake();
  }

  #poke(): void {
    this.#wake();
  }

  async #follow(sid: string, route: Route, ms: number): Promise<void> {
    const { clock, pace } = this.#means;
    /** Since when the node does not know the session. */
    let lost: number | null = null;
    for await (const { status, said } of waits(this.#means, route, ms, this.#end.signal, this.#onAttention)) {
      const isLost = status === 404 && said.get("error") === NOT_FOUND;
      lost = isLost ? (lost ?? clock.now()) : null;
      // Vibe Island may not list a session at once that has just begun.
      const isMissing = lost !== null && (isLocalSid(route.name) || clock.now() - lost >= pace.missingMs);
      const activity = isMissing ? MISSING : status === 200 ? (said.get("activity") ?? null) : null;
      this.#rows.set(sid, rowOf(sid, activity, isLost ? NOTHING : said));
      this.#poke();
      if (isRowOver(this.row(sid), this.#onAttention)) return;
    }
  }
}
