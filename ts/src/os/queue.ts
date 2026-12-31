/**
 * One thing after the other, where two at once would get in each other's way.
 *
 * Such as two writes of one file, or a look at a lock while somebody takes it. What belongs to
 * different names goes on side by side.
 */

export class Queue {
  /** The last piece of work for each name. */
  readonly #last = new Map<string, Promise<unknown>>();

  /** Begins as soon as all that was asked for before under this name is over. */
  async run<T>(name: string, work: () => Promise<T>): Promise<T> {
    const before = this.#last.get(name) ?? Promise.resolve();
    // Whoever has asked for the work before gets its error.
    const mine = before.catch(() => undefined).then(work);
    this.#last.set(name, mine);
    try {
      return await mine;
    } finally {
      if (this.#last.get(name) === mine) this.#last.delete(name);
    }
  }
}
