/**
 * Who has one of the few places for agents, and who is next in line for one.
 *
 * A command has a place for each of its turns. An agent that stays between its turns, as those of
 * acp: targets and plugins do, has one as long as its session is open. While such a session is
 * idle it can be offered: then it ends as soon as somebody needs its place.
 *
 * Nobody asks again and again. Whoever stands in line gets a place in the same moment in which it
 * is free, so nobody can come in between.
 */

import type { Clock } from "../os/clock.ts";
import { traceOf } from "../os/errors.ts";
import type { ControlPlane } from "./control-plane.ts";
import { refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { sayOnStderr } from "./store.ts";

/** Those that may have a limit of their own within that for all, such as the sessions of one plugin. */
export interface Group {
  readonly name: string;
  /** So many of them at the same time; null for no limit of their own. */
  readonly most: number | null;
}

/** For one that would rather wait for a place than be refused. */
export interface Line {
  /** So many milliseconds at most. After that it is refused like all others. */
  readonly ms: number;
  /** Called at once if there is a place, or as soon as it stands in line: what comes later is behind it. */
  readonly joined: () => void;
  /** While paused its slot-wait budget does not run down (SPEC §2.6). */
  readonly pause?: ControlPlane;
}

export interface Wish {
  readonly group?: Group | null;
  /** Only for a new session. Of one that others know, two could stand in line. */
  readonly line?: Line | null;
}

/** An idle session whose place somebody else may have. */
export interface Offer {
  /** Whether it can be opened again. Then nothing is lost, so it goes before those that cannot. */
  readonly comesBack: boolean;
  /** Ends it. Whoever gets its place begins only when that is done: both may need the same app. */
  readonly end: () => Promise<void>;
}

interface Held<T> {
  readonly one: T;
  readonly group: string | null;
  /** Null as long as it is at work, or nobody else may have its place. `number` is their order. */
  readonly offer: (Offer & { readonly number: number }) | null;
  /** Its place belongs to somebody else already, but it has not ended yet. */
  readonly isLeaving: boolean;
}

interface Waiting<T> {
  readonly one: T;
  readonly group: Group | null;
  readonly tell: (answer: Promise<Answer | null>) => void;
  readonly pause?: ControlPlane;
}

/** What became of a wish: the name of the limit that is full, or a place, and who has to go for it. */
type Given<T> = { readonly full: string } | { readonly full: null; readonly leaves: Held<T> | null };

export interface PlacesParts {
  /** Of the agents, for the words of a refusal. */
  readonly kind: string;
  /** So many places there are. */
  readonly most: number;
  readonly clock: Clock;
  readonly say?: (line: string) => void;
}

/** `T` is what runs in a place: a turn, or a whole session. */
export class Places<T extends { readonly sid: string }> {
  readonly #kind: string;
  readonly #most: number;
  readonly #clock: Clock;
  readonly #say: (line: string) => void;
  /** By sid. One that is leaving is still here, so that nobody opens its session before it has ended. */
  readonly #held = new Map<string, Held<T>>();
  /** Aborted in close(): wakes pause waits in take(). */
  readonly #shut = new AbortController();
  #line: readonly Waiting<T>[] = [];
  #offers = 0;
  #isClosed = false;

  constructor({ kind, most, clock, say = sayOnStderr }: PlacesParts) {
    this.#kind = kind;
    this.#most = most;
    this.#clock = clock;
    this.#say = say;
  }

  /** Whether paihuo ends. */
  get isClosed(): boolean {
    return this.#isClosed;
  }

  get(sid: string): T | undefined {
    return this.#held.get(sid)?.one;
  }

  all(): T[] {
    return [...this.#held.values()].map(({ one }) => one);
  }

  /** Null if it has a place, else why not. If there is one, it is taken before this returns. */
  async take(one: T, { group = null, line = null }: Wish = {}): Promise<Answer | null> {
    if (this.#held.has(one.sid)) return refusal(409, `${this.#kind} turn in progress`);
    if (this.#isClosed) return refusal(503, "paihuo is stopping");
    const pause = line?.pause;
    while (pause?.paused && !this.#isClosed) await pause.waitWhilePaused(this.#shut.signal);
    if (this.#isClosed) return refusal(503, "paihuo is stopping");
    const given = this.#give(one, group);
    if (given.full !== null) return line === null ? isFull(given.full) : this.#inLine(one, group, line);
    line?.joined();
    return this.#afterEndOf(given.leaves);
  }

  /** The next one may begin now. */
  free(one: T): void {
    if (this.#held.get(one.sid)?.one !== one) return; // Its session may have another one by now.
    this.#held.delete(one.sid);
    this.#serve();
  }

  /** It is idle. If somebody needs its place, `end` is called, and nothing may begin in it any more. */
  offer(one: T, { comesBack, end }: Offer): void {
    const held = this.#held.get(one.sid);
    if (held?.one !== one || held.isLeaving) return;
    this.#offers += 1;
    this.#held.set(one.sid, { ...held, offer: { comesBack, end, number: this.#offers } });
    this.#serve();
  }

  /** It has work again, or its end has begun. False if its place belongs to somebody else already. */
  keep(one: T): boolean {
    const held = this.#held.get(one.sid);
    if (held?.one !== one || held.isLeaving) return false;
    this.#held.set(one.sid, { ...held, offer: null });
    return true;
  }

  /** Nobody gets a place any more. Those who have one keep it until they have ended. */
  close(): void {
    this.#isClosed = true;
    this.#shut.abort();
    const line = this.#line;
    this.#line = [];
    for (const { tell } of line) tell(Promise.resolve(refusal(503, "paihuo is stopping")));
  }

  #give(one: T, group: Group | null): Given<T> {
    const full = this.#limitFor(group);
    const leaves = full === null ? null : nextToGo(full.held);
    if (full !== null && leaves === null) return { full: full.name };
    if (leaves !== null) this.#held.set(leaves.one.sid, { ...leaves, offer: null, isLeaving: true });
    this.#held.set(one.sid, { one, group: group?.name ?? null, offer: null, isLeaving: false });
    return { full: null, leaves };
  }

  /** The limit that one more would pass, and those of which one could make room; null if there is none. */
  #limitFor(group: Group | null): { readonly name: string; readonly held: readonly Held<T>[] } | null {
    const held = [...this.#held.values()].filter(({ isLeaving }) => !isLeaving);
    if (group !== null && group.most !== null) {
      const own = held.filter((other) => other.group === group.name);
      // After its limit became lower, one that makes room would not be enough.
      if (own.length >= group.most) return { name: group.name, held: own.length === group.most ? own : [] };
    }
    return held.length < this.#most ? null : { name: this.#kind, held };
  }

  #inLine(one: T, group: Group | null, { ms, joined, pause }: Line): Promise<Answer | null> {
    const { promise, resolve } = Promise.withResolvers<Answer | null>();
    const abort = new AbortController();
    let endsAt = this.#clock.now() + ms;
    let callOff: (() => void) | undefined;
    let offPause: (() => void) | undefined;
    let offUnpause: (() => void) | undefined;
    let freezing = false;
    let waiting!: Waiting<T>;
    const drop = (answer: Answer | null): void => {
      abort.abort();
      callOff?.();
      offPause?.();
      offUnpause?.();
      resolve(answer);
    };
    const onTime = (): void => {
      if (pause?.paused) {
        if (freezing) return;
        freezing = true;
        const frozenAt = this.#clock.now();
        void pause.waitWhilePaused(abort.signal).then(() => {
          freezing = false;
          if (abort.signal.aborted) return;
          endsAt += this.#clock.now() - frozenAt;
          onTime();
        });
        return;
      }
      if (this.#clock.now() < endsAt) {
        callOff = this.#clock.after(endsAt - this.#clock.now(), onTime);
        return;
      }
      this.#line = this.#line.filter((other) => other !== waiting);
      drop(isFull(this.#limitFor(group)?.name ?? this.#kind));
    };
    const freezeIfPaused = (): void => {
      if (!pause?.paused || freezing) return;
      freezing = true;
      callOff?.();
      const frozenAt = this.#clock.now();
      void pause.waitWhilePaused(abort.signal).then(() => {
        freezing = false;
        if (abort.signal.aborted) return;
        endsAt += this.#clock.now() - frozenAt;
        arm();
      });
    };
    const arm = (): void => {
      callOff?.();
      if (pause?.paused) return freezeIfPaused();
      onTime();
    };
    const tell = (answer: Promise<Answer | null>): void => {
      abort.abort();
      callOff?.();
      offPause?.();
      offUnpause?.();
      void answer.then(resolve);
    };
    offPause = pause?.onPause(freezeIfPaused);
    offUnpause = pause?.onUnpause(() => this.#serve());
    waiting = pause === undefined ? { one, group, tell } : { one, group, tell, pause };
    this.#line = [...this.#line, waiting];
    joined();
    arm();
    return promise;
  }

  /** Gives the first ones in line what is free now. One whose group is full keeps no other waiting. */
  #serve(): void {
    for (const waiting of this.#line) {
      if (waiting.pause?.paused) continue;
      const given = this.#give(waiting.one, waiting.group);
      if (given.full !== null) continue;
      this.#line = this.#line.filter((other) => other !== waiting);
      waiting.tell(this.#afterEndOf(given.leaves));
    }
  }

  async #afterEndOf(leaves: Held<T> | null): Promise<null> {
    if (leaves === null || leaves.offer === null) return null;
    try {
      await leaves.offer.end();
    } catch (error) {
      this.#say(traceOf(error)); // Whoever has its place now must not suffer.
    }
    this.free(leaves.one); // Else nobody could open its session again.
    return null;
  }
}

/** Ends all that have a place, side by side, and gives nobody one any more. */
export async function endAllIn<T extends { readonly sid: string; stop(reason: string): Promise<void> }>(places: Places<T>, reason: string): Promise<void> {
  places.close();
  await Promise.all(places.all().map((one) => one.stop(reason)));
}

function isFull(name: string): Answer {
  return refusal(429, `${name} concurrency limit`);
}

/** Of those that are offered: one that can come back, and of these the one that is idle for longest. */
function nextToGo<T>(held: readonly Held<T>[]): Held<T> | null {
  const offered = held.flatMap((one) => (one.offer === null ? [] : { one, ...one.offer }));
  const inOrder = offered.sort((a, b) => Number(b.comesBack) - Number(a.comesBack) || a.number - b.number);
  return inOrder[0]?.one ?? null;
}
