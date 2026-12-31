/**
 * Codex keeps each message twice: as an item for the model, and as an event for the screen. One of the
 * two is taken for the conversation. Here is counted what is only in the other one.
 */

import { strip } from "../os/text.ts";

interface Message {
  readonly id: string | null;
  readonly text: string;
}

/** The two stand next to each other. To look for one among many more would take long. */
const NEAR = 20;

export class Pairs {
  /** Messages whose other form has not come yet. */
  readonly #taken: Message[] = [];
  readonly #others: Message[] = [];
  #missing = 0;

  /** A message in the form that is taken. */
  take(id: string | null, text: string): void {
    const found = this.#others.findIndex((other) => isIn({ id, text }, other));
    if (found >= 0) this.#others.splice(found, 1);
    else if (this.#taken.push({ id, text }) > NEAR) this.#taken.shift();
  }

  /** And in the other one. */
  see(id: string | null, text: string): void {
    const found = this.#taken.findIndex((one) => isIn(one, { id, text }));
    if (found >= 0) this.#taken.splice(found, 1);
    else if (this.#others.push({ id, text }) > NEAR) {
      this.#others.shift();
      this.#missing += 1;
    }
  }

  /** How many have not been taken. */
  get missing(): number {
    return this.#missing + this.#others.length;
  }
}

/**
 * Whether the words of one message are in another one. One form may have more: what the model says to
 * the program is not shown. So all lines have to be there, in their order.
 */
function isIn(whole: Message, part: Message): boolean {
  if (whole.text === part.text || (part.id !== null && whole.id === part.id)) return true;
  let from = 0;
  return part.text.split("\n").map(strip).every((line) => {
    const at = whole.text.indexOf(line, from);
    from = at + line.length;
    return at >= 0;
  });
}
