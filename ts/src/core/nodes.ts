/**
 * The other machines with a paihuo, from nodes.json.
 *
 * The name of one stands before a target or a sid that is there: "box/cli:codex". Every question to
 * it says that another paihuo asks, and then it uses only what is its own. So two machines can have
 * each other in their config.
 */

import { refusal } from "./answer.ts";
import { accessIn, tokenInFile } from "./remote.ts";
import type { Access } from "./remote.ts";
import type { Targets } from "./targets.ts";

const NAME = /^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/;
/** For what another paihuo wants from a node of ours. */
export const SECOND_HOP = refusal(400, "no second hop");

export interface Node extends Access {
  readonly name: string;
}

/** Where something is, and what it is called there. */
export interface Route {
  readonly node: Node;
  readonly name: string;
}

export class Nodes {
  readonly #targets: Pick<Targets, "nodes">;
  readonly #say: (line: string) => void;
  readonly #warned = new Set<string>();

  /** Of the targets it needs only their files. */
  constructor(targets: Pick<Targets, "nodes">, say: (line: string) => void) {
    this.#targets = targets;
    this.#say = say;
  }

  /** The first entry of each name that can be used. The file is read at every use, and never written. */
  async all(): Promise<Node[]> {
    const found = new Map<string, Node>();
    for (const item of await this.#targets.nodes()) {
      const name = item.get("name");
      if (typeof name !== "string" || !NAME.test(name)) continue;
      if (item.has("token") || item.has("key")) {
        this.#warn(name);
        continue;
      }
      const access = accessIn(item);
      // Every paihuo needs its key, and a query has no meaning here.
      if (access === null || access.url.includes("?") || (access.tokenEnv ?? access.tokenFile) === null) continue;
      if (!found.has(name)) found.set(name, { ...access, name });
    }
    return [...found.values()];
  }

  async count(): Promise<number> {
    return (await this.all()).length;
  }

  /** For the name of a target or a session: null if it does not begin with that of a node. */
  async route(name: string): Promise<Route | null> {
    return (await this.routes([name]))[0] ?? null;
  }

  /** The same for several, with one look at the file, and with none if there is no "/" in them. */
  async routes(names: readonly string[]): Promise<(Route | null)[]> {
    const all = names.some((name) => name.includes("/")) ? await this.all() : [];
    return names.map((name) => {
      const slash = name.indexOf("/");
      const node = slash < 0 ? undefined : all.find((one) => one.name === name.slice(0, slash));
      return node === undefined ? null : { node, name: name.slice(slash + 1) };
    });
  }

  #warn(name: string): void {
    if (this.#warned.has(name)) return;
    this.#warned.add(name);
    this.#say(tokenInFile("node", name));
  }
}
