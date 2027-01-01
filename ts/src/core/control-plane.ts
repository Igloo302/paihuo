/**
 * In-memory control-plane dispatch gate and lightweight SSE event broadcaster.
 *
 * Mirrors the Python reference contract in SPEC.md section 2.6:
 * - Only blocks new dispatches while paused (existing turns, /send, /stop, reads continue).
 * - Broadcasts lightweight counters and gate state (never prompts, raw logs, or secrets).
 */

import { utcStamp } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { isTruthy } from "../os/json.ts";
import type { Writable } from "../os/json.ts";
import { isOnNode } from "./session.ts";
import type { Store } from "./store.ts";

const DEFAULT_KEEPALIVE_MS = 20_000;
const MIN_KEEPALIVE_SEC = 0.05;
const MAX_KEEPALIVE_SEC = 300.0;

export interface StatusSnapshot {
  readonly seq: number;
  readonly reason: string;
  readonly paused: boolean;
  readonly running: number;
  readonly attention: number;
  readonly failed: number;
  readonly ts: string;
}

/** SSE and JSON bodies need a Writable; the snapshot interface is not one by itself. */
export function statusSnapshotWritable(snapshot: StatusSnapshot): Writable {
  return {
    seq: snapshot.seq,
    reason: snapshot.reason,
    paused: snapshot.paused,
    running: snapshot.running,
    attention: snapshot.attention,
    failed: snapshot.failed,
    ts: snapshot.ts,
  };
}

export type ControlEventListener = (seq: number, reason: string) => void;

function readKeepaliveMs(environment: Readonly<Record<string, string | undefined>>): number {
  const raw = environment["PAIHUO_SSE_KEEPALIVE_SEC"];
  if (raw === undefined || raw.trim() === "") return DEFAULT_KEEPALIVE_MS;
  const value = Number(raw);
  if (Number.isFinite(value) && value >= MIN_KEEPALIVE_SEC && value <= MAX_KEEPALIVE_SEC) {
    return Math.round(value * 1000);
  }
  return DEFAULT_KEEPALIVE_MS;
}

export class ControlPlane {
  readonly keepaliveMs: number;
  #paused = false;
  #seq = 0;
  #lastReason = "snapshot";
  readonly #unpauseListeners = new Set<() => void>();
  readonly #pauseListeners = new Set<() => void>();
  readonly #eventListeners = new Set<ControlEventListener>();

  constructor(environment: Readonly<Record<string, string | undefined>> = {}) {
    this.keepaliveMs = readKeepaliveMs(environment);
  }

  get paused(): boolean {
    return this.#paused;
  }

  get seq(): number {
    return this.#seq;
  }

  setPaused(paused: boolean): { readonly paused: boolean } {
    if (this.#paused === paused) return { paused: this.#paused };
    this.#paused = paused;
    this.#seq += 1;
    this.#lastReason = "pause";
    const listeners = paused ? this.#pauseListeners : this.#unpauseListeners;
    for (const listener of [...listeners]) listener();
    this.#emit(this.#seq, "pause");
    return { paused: this.#paused };
  }

  notify(reason = "state"): void {
    this.#seq += 1;
    this.#lastReason = reason || "state";
    this.#emit(this.#seq, this.#lastReason);
  }

  onUnpause(listener: () => void): () => void {
    this.#unpauseListeners.add(listener);
    return () => {
      this.#unpauseListeners.delete(listener);
    };
  }

  onPause(listener: () => void): () => void {
    this.#pauseListeners.add(listener);
    return () => {
      this.#pauseListeners.delete(listener);
    };
  }

  /** How many pause/unpause hooks are registered (tests only). */
  listenerCounts(): { readonly pause: number; readonly unpause: number } {
    return { pause: this.#pauseListeners.size, unpause: this.#unpauseListeners.size };
  }

  onEvent(listener: ControlEventListener): () => void {
    this.#eventListeners.add(listener);
    return () => {
      this.#eventListeners.delete(listener);
    };
  }

  async waitWhilePaused(signal: AbortSignal): Promise<void> {
    if (!this.#paused || signal.aborted) return;
    await new Promise<void>((resolve) => {
      const done = (): void => {
        offUnpause();
        signal.removeEventListener("abort", done);
        resolve();
      };
      const offUnpause = this.onUnpause(() => {
        if (!this.#paused) done();
      });
      signal.addEventListener("abort", done, { once: true });
      if (!this.#paused || signal.aborted) done();
    });
  }

  snapshot(store: Store | null, clock: Clock, reason?: string): StatusSnapshot {
    let running = 0;
    let attention = 0;
    let failed = 0;
    for (const [, entry] of store?.entries() ?? []) {
      if (isOnNode(entry) || isTruthy(entry.get("archived"))) continue;
      const activity = entry.get("activity");
      if (activity === "processing") running += 1;
      if (isTruthy(entry.get("attention"))) attention += 1;
      if (activity === "failed") failed += 1;
    }
    return {
      seq: this.#seq,
      reason: reason ?? this.#lastReason,
      paused: this.#paused,
      running,
      attention,
      failed,
      ts: utcStamp(clock.date()),
    };
  }

  #emit(seq: number, reason: string): void {
    for (const listener of [...this.#eventListeners]) listener(seq, reason);
  }
}
