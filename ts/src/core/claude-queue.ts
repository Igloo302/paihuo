/**
 * The messages that the user has sent while the agent was at work, and that it has not taken yet.
 *
 * Claude Code notes down when one comes into its queue and when one leaves it, but not always which
 * one leaves. So their number counts, and what was said later in the conversation has not waited.
 */

import type { JsonObject } from "../os/json.ts";
import { strip } from "../os/text.ts";
import { saidIn } from "./claude-words.ts";
import type { Gaps } from "./gaps.ts";
import { mayHaveWords, textIn } from "./json-lines.ts";

export class Waiting {
  #count = 0;
  /** What has come since nobody was waiting, where in the file, and how much of it was said later. */
  #texts = new Map<string, { readonly places: number[]; said: number }>();
  /** What the line before has put into the queue. If one leaves right after it, it is this one. */
  #newest: string | null = null;

  /** One line about the queue. */
  take(line: JsonObject, at: number, gaps: Gaps): void {
    const [operation, content] = [textIn(line, "operation") ?? "", line.get("content")];
    const newest = this.#newest;
    this.#newest = null;
    if (operation === "enqueue") {
      const text = strip(textIn(line, "content") ?? "");
      const known = this.#texts.get(text) ?? { places: [], said: 0 };
      known.places.push(at);
      this.#texts.set(text, known);
      this.#count += 1;
      this.#newest = text;
    } else if (operation === "dequeue" || operation === "remove") {
      this.said(textIn(line, "content") ?? newest ?? "", at);
      this.#count = Math.max(0, this.#count - 1);
    } else if (operation === "popAll") this.#count = 0; // He has taken them back, to write on.
    else if (mayHaveWords(content, true)) gaps.unknown(`queue-operation/${operation}`);
    if (this.#count === 0) this.#texts = new Map();
  }

  /** Something that the user has said at a place in the file. */
  said(text: string, at: number): void {
    const known = this.#texts.get(strip(text));
    if (known !== undefined && (known.places[known.said] ?? at) < at) known.said += 1;
  }

  /** How many of his messages have waited to the end. The program sends some itself. */
  get left(): number {
    const his = [...this.#texts].filter(([text]) => text === "" || saidIn(text).kind !== "nothing");
    return Math.min(this.#count, his.reduce((sum, [, { places, said }]) => sum + places.length - said, 0));
  }
}
