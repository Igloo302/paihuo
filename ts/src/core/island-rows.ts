/** The rows of sessions of Vibe Island in a wait for several: trouble with it does not hide the others. */

import type { JsonValue } from "../os/json.ts";
import { oneLine } from "../os/text.ts";
import type { Answer } from "./answer.ts";
import { IslandWatch } from "./island-watch.ts";
import type { WatchParts } from "./island-watch.ts";
import { detailsOf } from "./session.ts";
import { conclusionIn, isRowOver, statusOf } from "./summary.ts";
import type { WaitRow } from "./summary.ts";
import type { Asked } from "./until-over.ts";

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

  /** The sids whose turns are not over. */
  #active(): string[] {
    return [...this.#rows].filter(([, row]) => !isRowOver(row)).map(([sid]) => sid);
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
