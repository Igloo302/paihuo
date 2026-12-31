/**
 * All sessions, in memory. One writer puts them into registry.json.
 *
 * Every answer reads the Store, and change() is the only way to change a session. It is
 * synchronous, so between a look and a change nothing else can come. After every `await` the entry
 * has to be read again. Whoever needs a change to outlive a crash waits for saved().
 */

import { systemClock } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { replaceFile } from "../os/files.ts";
import { isJsonList, isJsonObject } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { Bus } from "./bus.ts";
import type { Change, Listener, Why } from "./bus.ts";
import { frozen, withFields, withoutFields } from "./frozen.ts";
import type { Entry, Fields } from "./frozen.ts";
import { readRegistry, registryText } from "./registry.ts";
import type { Registry } from "./registry.ts";
import { Running } from "./running.ts";
import { Writer } from "./writer.ts";
import type { Disk } from "./writer.ts";

/** Why somebody changes a session. The other two are for the Store to say. */
export type ChangeWhy = Exclude<Why, "remove" | "undo">;

export interface StoreParts {
  readonly clock?: Clock;
  /** Takes a line for stderr. */
  readonly say?: (line: string) => void;
  /** Writes a whole file, or leaves the old one and fails. */
  readonly disk?: Disk;
}

export function sayOnStderr(line: string): void {
  process.stderr.write(`${line}\n`);
}

export class Store {
  readonly #writer: Writer;
  readonly #bus: Bus;
  readonly #runs: Map<string, JsonValue>;
  readonly #sessions: Map<string, JsonValue>;
  readonly #running: Running;
  /** While a record() waits for the disk: which change has set each field of its session last. */
  readonly #setBy = new Map<string, Map<string, number>>();

  /** Reads the file. Only one Store may have it, so the lock of the folder has to come first. */
  static async open(path: string, parts: StoreParts = {}): Promise<Store> {
    const { clock = systemClock, say = sayOnStderr, disk = replaceFile } = parts;
    return new Store(path, { clock, say, disk }, await readRegistry(path, clock, say));
  }

  private constructor(path: string, { clock, say, disk }: Required<StoreParts>, { runs, sessions }: Registry) {
    const text = (): string => registryText({ runs: this.#runs, sessions: this.#sessions });
    this.#writer = new Writer({ path, clock, say, disk, text });
    this.#bus = new Bus(say);
    this.#running = new Running(clock);
    this.#runs = new Map(runs);
    this.#sessions = new Map(sessions);
  }

  get(sid: string): Entry | undefined {
    const found = this.#sessions.get(sid);
    return isJsonObject(found) ? found : undefined;
  }

  /** All names in the file, in the order of their start; also of entries that are no objects. */
  sids(): string[] {
    return [...this.#sessions.keys()];
  }

  entries(): (readonly [string, Entry])[] {
    return [...this.#sessions].filter((pair): pair is [string, Entry] => isJsonObject(pair[1]));
  }

  /** The sessions of a run, in the order of their start. */
  run(name: string): string[] {
    const items = this.#runs.get(name);
    const sids = isJsonList(items) ? items.map(sidIn) : [];
    return [...new Set(sids)].filter((sid): sid is string => sid !== null && sid !== "");
  }

  /** The number of the latest turn that this paihuo has begun; 0 if there is none. */
  turnOf(sid: string): number {
    return this.#running.number(sid);
  }

  /** Whether a turn has begun here and not ended. What an entry says may be from before a crash. */
  isRunning(sid: string): boolean {
    return this.spent(sid) !== null;
  }

  /** The milliseconds since the running turn has begun; null if none runs. */
  spent(sid: string): number | null {
    return this.#running.spent(sid);
  }

  /**
   * The command of the running turn is over, and only what it has left behind may still say
   * something. Returns the milliseconds that it took: nobody is told more from now on.
   */
  stopClock(sid: string): number | null {
    return this.#running.stopClock(sid);
  }

  /**
   * A session is about to have a next turn, but nobody knows yet whether that can begin. Until
   * then it counts as running, and its entry stays as the last turn has left it. Returns a
   * function that calls it off.
   */
  prepare(sid: string): () => void {
    const callOff = this.#running.prepare(sid);
    return () => {
      const entry = callOff() ? this.get(sid) : undefined;
      if (entry !== undefined) this.#bus.tell([{ sid, why: "progress", before: entry, after: entry }]);
    };
  }

  isPreparing(sid: string): boolean {
    return this.#running.isPreparing(sid);
  }

  /** Calls for every change, in their order. Returns a function that ends that. */
  on(listener: Listener): () => void {
    return this.#bus.on(listener);
  }

  /**
   * Changes a session, or begins one with "begin" or "elsewhere". Undefined if there is no such
   * session: one that is stopped while it starts was never there. With the number of a turn that is
   * not the latest any more, nothing happens: the end of an old process may come after the next
   * turn has begun.
   */
  change(sid: string, why: ChangeWhy, fields: Fields, turn = this.turnOf(sid)): Entry | undefined {
    const before = this.get(sid);
    const isElsewhere = why === "elsewhere"; // Whoever runs it gives it its name, maybe twice. Then the last one counts.
    if (before === undefined && !isElsewhere && (why !== "begin" || this.#sessions.has(sid))) return undefined;
    if (turn !== this.turnOf(sid)) return before;
    const after = withFields(before, fields);
    for (const name of Object.keys(fields)) this.#setBy.get(sid)?.set(name, this.#writer.changes);
    this.#sessions.set(sid, after);
    if (before === undefined || isElsewhere) this.#addToRun(sid, after);
    if (why === "begin") this.#running.begin(sid);
    if (why === "end") this.#running.end(sid);
    this.#changed([{ sid, why, before, after }]);
    return after;
  }

  /**
   * change(), and waits for the disk. If that fails, the change is undone and the error thrown:
   * for a message that must not go out, or an answer that would be wrong after a crash. Those who
   * do this with the same session have to wait for each other, or one would bring back the other.
   */
  async record(sid: string, why: ChangeWhy, fields: Fields): Promise<Entry | undefined> {
    const before = this.get(sid);
    const own = this.#writer.changes;
    const setBy = new Map<string, number>();
    this.#setBy.set(sid, setBy);
    try {
      const after = this.change(sid, why, fields);
      if (after === undefined) return undefined;
      await this.#writer.saved(() => {
        if (why === "begin") this.#running.end(sid);
        this.#undo(sid, before, Object.keys(fields).filter((name) => setBy.get(name) === own));
      });
      return after;
    } finally {
      this.#setBy.delete(sid);
    }
  }

  /** Removes fields from a session and waits for the disk. Undoes if saving fails. */
  async recordWithout(sid: string, why: ChangeWhy, names: readonly string[]): Promise<Entry | undefined> {
    const before = this.get(sid);
    if (before === undefined) return undefined;
    const kept = names.filter((name) => before.has(name));
    if (kept.length === 0) return before;
    const own = this.#writer.changes;
    const setBy = new Map<string, number>();
    this.#setBy.set(sid, setBy);
    try {
      const after = withoutFields(before, kept);
      for (const name of kept) setBy.set(name, own);
      this.#sessions.set(sid, after);
      this.#changed([{ sid, why, before, after }]);
      await this.#writer.saved(() => {
        this.#undo(sid, before, kept.filter((name) => setBy.get(name) === own));
      });
      return after;
    } finally {
      this.#setBy.delete(sid);
    }
  }

  /** Forgets sessions, and the runs that this leaves empty. */
  remove(sids: ReadonlySet<string>): void {
    this.#remove(sids, "remove");
  }

  /** All changes so far are on the disk. If it refuses them, they stay and are tried again. */
  async saved(): Promise<void> {
    if (!this.#writer.isDone) await this.#writer.saved();
  }

  /** For the end of the server: a last try to write what is not on the disk yet. */
  async end(): Promise<void> {
    await this.saved().catch(() => undefined); // The writer has told why.
    this.#writer.end();
  }

  #addToRun(sid: string, entry: Entry): void {
    const run = entry.get("run");
    if (typeof run !== "string" || run === "") return;
    const items = this.#runs.get(run);
    const item = new Map([["sid", sid], ["at", entry.get("at") ?? null]]);
    this.#runs.set(run, frozen([...(isJsonList(items) ? items : []), item]));
  }

  #remove(sids: ReadonlySet<string>, why: "remove" | "undo"): void {
    const known = [...sids].filter((sid) => this.#sessions.has(sid));
    if (known.length === 0) return;
    const gone = known.map((sid) => ({ sid, why, before: this.get(sid), after: undefined }));
    for (const sid of known) {
      this.#sessions.delete(sid);
      this.#running.forget(sid);
    }
    for (const [run, items] of this.#runs) {
      if (!isJsonList(items)) continue;
      const left = items.filter((item) => !sids.has(sidIn(item) ?? ""));
      if (left.length === 0 && items.length > 0) this.#runs.delete(run);
      else if (left.length < items.length) this.#runs.set(run, frozen(left));
    }
    this.#changed(gone);
  }

  /** Puts back what a change has set. `names` are the fields that nobody else has set since. */
  #undo(sid: string, before: Entry | undefined, names: readonly string[]): void {
    const now = this.get(sid);
    if (now === undefined) return;
    if (before === undefined) return this.#remove(new Set([sid]), "undo");
    const old = names.filter((name) => before.has(name)).map((name) => [name, before.get(name) ?? null] as const);
    const fixed = withFields(withoutFields(now, names.filter((name) => !before.has(name))), Object.fromEntries(old));
    this.#sessions.set(sid, fixed);
    this.#changed([{ sid, why: "undo", before: now, after: fixed }]);
  }

  #changed(news: readonly Change[]): void {
    this.#writer.note(news.length);
    this.#bus.tell(news);
  }
}

/** The session that an item of a run stands for. Old ones are only the sid. */
function sidIn(item: JsonValue): string | null {
  const sid = isJsonObject(item) ? item.get("sid") : item;
  return typeof sid === "string" ? sid : null;
}
