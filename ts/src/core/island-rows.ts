/** The rows of sessions of Vibe Island in a wait for several: trouble with it does not hide the others. */

import type { JsonValue } from "../os/json.ts";
import { oneLine } from "../os/text.ts";
import type { Answer } from "./answer.ts";
import { FETCH_MS, fetchConclusion } from "./elsewhere.ts";
import { IslandWatch } from "./island-watch.ts";
import type { WatchParts } from "./island-watch.ts";
import { detailsOf } from "./session.ts";
import { MISSING, conclusionIn, isTurnOver, statusOf } from "./summary.ts";
import type { WaitRow } from "./summary.ts";
import type { Asked } from "./wait.ts";

/** So many of its commands at the same time, for the conclusions. */
const SIDE_BY_SIDE = 4;

export class IslandRows implements Asked {
  readonly #parts: WatchParts;
  readonly #watch: IslandWatch;
  /** The targets of its sessions, as far as we know them. */
  readonly #targets = new Map<string, JsonValue | undefined>();
  readonly #rows = new Map<string, WaitRow>();
  /** How long a look took that had no answer. */
  #lostMs = 0;

  constructor(parts: WatchParts) {
    this.#parts = parts;
    this.#watch = new IslandWatch(parts, []);
  }

  /** One more session. Returns a function that gives its row. */
  add(sid: string, target: JsonValue | undefined): () => WaitRow {
    this.#watch.add(sid);
    this.#targets.set(sid, target);
    this.#rows.set(sid, this.#row(sid, null));
    return () => this.#rows.get(sid) ?? {};
  }

  /** A look that would take as long as the last one is not begun if the wait is over before that. */
  next(end: number): number {
    const { next } = this.#watch;
    return this.#active().length === 0 || (this.#lostMs > 0 && next + this.#lostMs > end) ? Infinity : next;
  }

  async ask(): Promise<Answer | null> {
    const { island, clock } = this.#parts;
    const [active, began] = [this.#active(), clock.now()];
    const refused = await this.#watch.look();
    if (refused?.status === 503) return refused; // paihuo ends.
    this.#lostMs = refused?.status === 504 ? clock.now() - began : 0;
    // A session may go on, so it is asked for again. But without Vibe Island nobody will ever know.
    const isLost = refused !== null && !(await island.isThere());
    for (const sid of active) this.#rows.set(sid, refused === null ? this.#row(sid, this.#watch.activityOf(sid)) : this.#rowOfTrouble(sid, refused, isLost));
    return null;
  }

  /** The same rows, and in ours the conclusions of the turns that are over. For all of them together there are a few seconds. */
  async withConclusions(rows: readonly WaitRow[], ends: readonly AbortSignal[]): Promise<readonly WaitRow[]> {
    const { island, clock } = this.#parts;
    const [until, found] = [clock.now() + FETCH_MS, new Map<WaitRow, WaitRow>()];
    const wanted = rows.filter((row) => this.#rows.get(String(row["sid"])) === row && isTurnOver(row["activity"]) && row["error"] === undefined);
    for (let at = 0; at < wanted.length; at += SIDE_BY_SIDE) {
      await Promise.all(wanted.slice(at, at + SIDE_BY_SIDE).map(async (row) => {
        const fetched = await fetchConclusion(() => island.conclusion(String(row["sid"])), clock, until, ends);
        found.set(row, { ...row, ...fetched, status: statusOf(row["activity"] ?? null, fetched.result, fetched.error ?? "") });
      }));
    }
    return rows.map((row) => found.get(row) ?? row);
  }

  /** The sids whose turns are not over. */
  #active(): string[] {
    return [...this.#rows].filter(([, { activity }]) => !isTurnOver(activity) && activity !== MISSING).map(([sid]) => sid);
  }

  /** The conclusion is asked for when all is over. */
  #row(sid: string, activity: JsonValue): WaitRow {
    const { attention, ...numbers } = detailsOf(this.#watch.rowOf(sid) ?? undefined);
    const more = { error: undefined, stderr: undefined, result: "", status: statusOf(activity, "", "") };
    return { sid, activity, ...numbers, target: this.#targets.get(sid), attention, ...more };
  }

  #rowOfTrouble(sid: string, { body }: Answer, isLost: boolean): WaitRow {
    const error = body["island"] === "not_running" ? "island not running" : oneLine(String(body["error"]));
    const stderr = typeof body["stderr"] === "string" && body["stderr"] !== "" ? body["stderr"] : undefined;
    const row = { ...this.#row(sid, isLost ? "failed" : null), ...detailsOf(undefined), attention: undefined };
    return { ...row, error, stderr, result: isLost ? conclusionIn(`FAIL ${error}`) : "", status: "failed" };
  }
}
