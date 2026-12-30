/**
 * Time for limits and durations, and time stamps.
 *
 * On a Mac the clock of Node goes on while the computer sleeps; that of Python stands still. With
 * the first, a task with a limit of ten minutes would be ended as soon as the lid is opened. So
 * everything that waits or measures uses a Clock, and a test can have one that it moves by hand.
 */

import { setMaxListeners } from "node:events";

import { asNumber } from "./json.ts";
import type { JsonValue } from "./json.ts";

const TICK_MS = 250;
/** So long a piece of work may keep all others waiting. */
const PIECE_MS = 5;
/** A gap between two looks that is no delay any more: the computer has slept. */
const SLEPT_MS = 1500;
const TIMER_MAX_MS = 2 ** 31 - 1; // One that is longer rings at once in Node.
const ISO_TIME = /^(\d{4}-\d\d-\d\d)[T ](\d\d:\d\d:\d\d)(\.\d+)?(?:Z|([+-])(\d\d):?([0-5]\d))?$/;

export interface Clock {
  /** Milliseconds without those in which the computer slept. Only differences mean something. */
  now(): number;
  /** Milliseconds since 1970, as the user's clock has them. For time stamps only. */
  date(): number;
  /** Calls once when `ms` have passed. Returns a function that calls it off. */
  after(ms: number, call: () => void): () => void;
}

/** Sleeps, but not past the end of one of these. */
export async function sleep(clock: Clock, ms: number, ...ends: readonly AbortSignal[]): Promise<void> {
  if (ends.some(({ aborted }) => aborted)) return;
  const { promise, resolve } = Promise.withResolvers<void>();
  const callOff = clock.after(ms, resolve);
  await unlessEnded(ends, promise).finally(callOff);
}

/** Aborted as soon as one of these is. Whoever does not need it any more calls `drop`: some signals last as long as paihuo. */
export function firstOf(...signals: readonly AbortSignal[]): { readonly signal: AbortSignal; readonly drop: () => void } {
  const first = endForAll();
  const end = (): void => first.abort();
  for (const signal of signals) {
    if (signal.aborted) end();
    signal.addEventListener("abort", end);
  }
  return { signal: first.signal, drop: () => signals.forEach((signal) => signal.removeEventListener("abort", end)) };
}

/** What a promise gives, or undefined if that takes longer than `ms`. */
export async function within<T>(clock: Clock, ms: number, promise: Promise<T>): Promise<T | undefined> {
  const late = Promise.withResolvers<undefined>();
  const cancel = clock.after(ms, () => late.resolve(undefined));
  try {
    return await Promise.race([promise, late.promise]);
  } finally {
    cancel();
  }
}

/** The same as soon as one of these signals ends it. */
export async function unlessEnded<T>(ends: readonly AbortSignal[], promise: Promise<T>): Promise<T | undefined> {
  const { promise: ended, resolve } = Promise.withResolvers<undefined>();
  const end = (): void => resolve(undefined);
  for (const signal of ends) signal.addEventListener("abort", end);
  if (ends.some(({ aborted }) => aborted)) end();
  try {
    return await Promise.race([promise, ended]);
  } finally {
    for (const signal of ends) signal.removeEventListener("abort", end);
  }
}

/**
 * Ends any number of waits at once. Not every version of Node lets that be: some take more than ten
 * who listen to one signal for a mistake, and say so on stderr.
 */
export function endForAll(): AbortController {
  const end = new AbortController();
  setMaxListeners(0, end.signal);
  return end;
}

export class SystemClock implements Clock {
  readonly #read: () => number;
  #last = 0;
  #lost = 0;
  #ticks = false;

  constructor(read: () => number = () => performance.now()) {
    this.#read = read;
  }

  now(): number {
    const read = this.#read();
    if (!this.#ticks) {
      // Without regular looks, every pause between two calls would seem to be sleep.
      this.#ticks = true;
      this.#last = read;
      setInterval(() => this.now(), TICK_MS).unref();
    }
    const gap = read - this.#last;
    if (gap > SLEPT_MS) this.#lost += gap - TICK_MS;
    this.#last = read;
    return read - this.#lost;
  }

  date(): number {
    return Date.now();
  }

  after(ms: number, call: () => void): () => void {
    const end = this.now() + ms;
    let timer: NodeJS.Timeout;
    const wait = (left: number): void => {
      timer = setTimeout(() => {
        // It also rings right after a sleep, long before its time.
        const rest = end - this.now();
        if (rest > 0) wait(rest);
        else call();
      }, Math.min(Math.max(0, Math.ceil(left)), TIMER_MAX_MS));
    };
    wait(ms);
    return () => clearTimeout(timer);
  }
}

/** The one that paihuo runs with. */
export const systemClock: Clock = new SystemClock();

/** For work that takes long. Nobody else gets an answer meanwhile, so between two steps it asks whether to pause. */
export class Pieces {
  #began = systemClock.now();

  get isLong(): boolean {
    return systemClock.now() - this.#began >= PIECE_MS;
  }

  /** Lets all others go first. */
  async pause(): Promise<void> {
    await new Promise((resolve) => setImmediate(resolve));
    this.#began = systemClock.now();
  }
}

/** For tests: it stands still until somebody moves it. */
export class HandClock implements Clock {
  #now = 0;
  #date: number;
  #timers: readonly { readonly at: number; readonly call: () => void }[] = [];

  constructor(date = 0) {
    this.#date = date;
  }

  now(): number {
    return this.#now;
  }

  date(): number {
    return this.#date;
  }

  after(ms: number, call: () => void): () => void {
    const timer = { at: this.#now + Math.max(0, ms), call };
    this.#timers = [...this.#timers, timer].sort((a, b) => a.at - b.at);
    return () => this.#drop(timer);
  }

  #drop(timer: object): void {
    this.#timers = this.#timers.filter((other) => other !== timer);
  }

  /** Lets time pass. All timers of this time ring, also those that are set meanwhile. */
  async advance(ms: number): Promise<void> {
    const end = this.#now + ms;
    for (;;) {
      await new Promise((resolve) => setImmediate(resolve)); // Who was woken may set another.
      const next = this.#timers[0];
      if (next === undefined || next.at > end) break;
      this.#drop(next);
      this.#pass(next.at - this.#now);
      next.call();
    }
    this.#pass(end - this.#now);
  }

  /** The computer sleeps: only the date goes on. */
  sleepFor(ms: number): void {
    this.#date += ms;
  }

  #pass(ms: number): void {
    this.#now += ms;
    this.#date += ms;
  }
}

/** A moment as registry.json has it: UTC in whole seconds. */
export function utcStamp(date: number): string {
  return `${new Date(date).toISOString().slice(0, 19)}Z`;
}

/** A duration for people: seconds with one digit after the point, rounded as Python does it. */
export function spentSeconds(ms: number): number {
  const seconds = ms / 1000;
  const half = seconds * 10 - Math.floor(seconds * 10) === 0.5 && Number.isInteger(seconds * 4);
  if (half) return (2 * Math.round(seconds * 5)) / 10; // Exactly between two: the even one.
  return Number(seconds.toFixed(1));
}

/**
 * createdAt as seconds since 1970, or null if it cannot be read.
 *
 * ISO 8601, UTC without an offset, or a number in seconds or milliseconds.
 */
export function createdSeconds(value: JsonValue | undefined): number | null {
  if (typeof value === "string") return isoSeconds(value);
  const number = asNumber(value);
  if (number === null || !(Math.abs(number) < 1e15)) return null;
  return Math.abs(number) >= 1e11 ? number / 1000 : number;
}

function isoSeconds(text: string): number | null {
  const found = ISO_TIME.exec(text);
  if (found === null) return null;
  const [, day = "", clock = "", fraction = "0", sign, hours = "0", minutes = "0"] = found;
  const date = Date.parse(`${day}T${clock}Z`);
  // Date.parse() takes the 30th of February for the 2nd of March, and 24:00 for the next day.
  if (day.startsWith("0000") || Number.isNaN(date) || utcStamp(date) !== `${day}T${clock}Z`) return null;
  const offset = Number(hours) * 3600 + Number(minutes) * 60;
  if (offset >= 86_400) return null;
  return date / 1000 - (sign === "-" ? -offset : offset) + Number(fraction);
}

/**
 * Lets Node tell of all that has happened until now, such as the exit of a process. One round of its
 * loop may have begun to look before that, so it takes two.
 */
export async function caughtUp(): Promise<void> {
  for (let round = 0; round < 2; round += 1) await new Promise<void>((resolve) => setImmediate(resolve));
}
