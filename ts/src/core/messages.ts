/**
 * Which messages have gone into sessions that run elsewhere.
 *
 * With a message a new turn may begin, and another machine or Vibe Island knows only the conclusion
 * of the last one. So nobody may ask for that of the turn before any more, or it would get a
 * foreign one.
 */

export class Messages {
  #count = 0;
  /** Where each one has gone that may have begun a turn, by its number. */
  readonly #sent = new Map<number, string>();

  /** `send` sends one, and gives what has come of it. `isRefused` tells whether surely nobody has taken it. */
  async sent<T>(sid: string, send: () => Promise<T>, isRefused: (told: T) => boolean): Promise<T> {
    const mine = (this.#count += 1);
    this.#sent.set(mine, sid); // Not only when the answer is there: the turn may be over by then.
    const told = await send();
    if (isRefused(told)) this.#sent.delete(mine);
    return told;
  }

  /** Tells later whether another turn may have begun in a session since this moment. */
  since(sid: string): () => boolean {
    const now = this.#count;
    // Whoever has the session also knows it by the beginning of its sid, so either one may be the shorter one.
    return () => [...this.#sent].some(([number, to]) => number > now && (sid.startsWith(to) || to.startsWith(sid)));
  }
}
