/**
 * Which messages have gone into sessions on other machines.
 *
 * With a message a new turn may begin, and a node knows only the conclusion of the last one. So
 * nobody may ask for that of the turn before any more, or it would get a foreign one.
 */

import { UNREACHABLE, WRONG_KEY } from "./node-answers.ts";
import type { Told } from "./node-answers.ts";
import type { Route } from "./nodes.ts";

export class Messages {
  #count = 0;
  /** The number of the last one that may have begun a turn, by the sid that it was sent to. */
  readonly #last = new Map<string, number>();

  /** `send` sends one, and gives what has come of it. */
  async sent(route: Route, send: () => Promise<Told>): Promise<Told> {
    const sid = sidOf(route);
    const [before, mine] = [this.#last.get(sid) ?? 0, (this.#count += 1)];
    this.#last.set(sid, mine); // Not only when the answer is there: the turn may be over by then.
    const told = await send();
    if (isRefused(told) && this.#last.get(sid) === mine) this.#last.set(sid, before);
    return told;
  }

  /** Tells later whether another turn may have begun in a session since this moment. */
  since(route: Route): () => boolean {
    const [sid, now] = [sidOf(route), this.#count];
    // A node also knows a session by the beginning of its sid.
    return () => [...this.#last].some(([asked, number]) => number > now && sid.startsWith(asked));
  }
}

function sidOf({ node, name }: Route): string {
  return `${node.name}/${name}`;
}

/** Whether the node has surely done nothing with it. */
function isRefused({ status, said, isFromNode }: Told): boolean {
  if (isFromNode) return status >= 400 && status < 500;
  return [UNREACHABLE, WRONG_KEY].some((error) => said.get("error") === error);
}
