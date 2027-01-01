/**
 * Control-plane API surface on Core (ingress/http.ts reads these members).
 */

import { endForAll } from "../os/clock.ts";
import { refusal } from "./answer.ts";
import type { Answer, Caller } from "./answer.ts";
import { toolsFor } from "./core-parts.ts";
import type { CoreParts, Opened, Tools } from "./core-parts.ts";

export abstract class CoreControl {
  readonly #parts: CoreParts;
  readonly #tools: Tools;
  readonly #ending = endForAll();
  #opened: Opened | null = null;
  readonly #openedWhen: () => Promise<Opened | null>;

  protected constructor(parts: CoreParts, openedWhen: () => Promise<Opened | null>) {
    this.#parts = parts;
    this.#tools = toolsFor(parts);
    this.#openedWhen = openedWhen;
  }

  protected get tools(): Tools {
    return this.#tools;
  }

  protected get parts(): CoreParts {
    return this.#parts;
  }

  protected get endingCtrl(): AbortController {
    return this.#ending;
  }

  protected get opened(): Opened | null {
    return this.#opened;
  }

  protected set opened(value: Opened | null) {
    this.#opened = value;
  }

  protected partsFrom(opened: Opened) {
    return { ...this.#tools, ...opened, ending: this.#ending.signal };
  }

  /** Whether the local dispatch gate currently blocks new starts. */
  get isPaused(): boolean {
    return this.#tools.control.paused;
  }

  get sseKeepaliveMs(): number {
    return this.#tools.control.keepaliveMs;
  }

  get ending(): AbortSignal {
    return this.#ending.signal;
  }

  get eventSeq(): number {
    return this.#tools.control.seq;
  }

  setPaused(caller: Caller, paused: boolean): Answer {
    if (caller.may !== "all") return refusal(403, "not allowed");
    return { status: 200, body: this.#tools.control.setPaused(paused) };
  }

  eventsSnapshot(reason?: string) {
    return this.#tools.control.snapshot(this.#opened?.store ?? null, this.#tools.clock, reason);
  }

  onControlEvent(listener: (seq: number, reason: string) => void): () => void {
    return this.#tools.control.onEvent(listener);
  }

  /** True after begin() has opened the store (GET /events waits for this). */
  async awaitOpened(): Promise<boolean> {
    return (await this.#openedWhen()) !== null;
  }
}
