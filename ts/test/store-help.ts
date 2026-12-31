/** What the tests of the Store need, and those of what waits for it: a disk that a test moves by hand. */

import assert from "node:assert/strict";
import type { TestContext } from "node:test";

import { Store } from "../src/core/store.ts";
import { installation } from "./core-help.ts";

export const turn = (): Promise<void> => new Promise((resolve) => setImmediate(resolve));
export const full = (): Error => Object.assign(new Error("ENOSPC"), { code: "ENOSPC", errno: -28 });

/** A disk that writes only when the test says so. */
export class HandDisk {
  text = "";
  /** Each text that a write has begun with. */
  readonly begun: string[] = [];
  #end: ((error?: Error) => void) | null = null;

  readonly write = async (_path: string, text: string): Promise<void> => {
    assert.equal(this.#end, null, "two writes at once");
    this.begun.push(text);
    await new Promise<void>((resolve, reject) => (this.#end = (error) => (error ? reject(error) : resolve())));
    this.text = text;
  };

  /** Ends the write that has begun, or will in a moment. */
  async end(error?: Error): Promise<void> {
    await turn();
    const end = this.#end;
    assert.ok(end, "nothing is being written");
    this.#end = null;
    end(error);
    await turn();
  }

  get isBusy(): boolean {
    return this.#end !== null;
  }
}

/** A Store on such a disk, after its first write. */
export async function handStore(t: TestContext, registry: object = { runs: {}, sessions: {} }) {
  const place = installation(t, registry);
  const disk = new HandDisk();
  const store = await Store.open(place.registry, { clock: place.clock, say: place.say, disk: disk.write });
  const first = store.saved();
  await disk.end();
  await first;
  return { store, disk, ...place };
}
