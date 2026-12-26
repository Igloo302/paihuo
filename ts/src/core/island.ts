/**
 * What Vibe Island would have to answer. There is no bridge to it yet, so the answers are those
 * of a machine that does not have it, also if it is there.
 */

import { expandUser } from "../os/paths.ts";
import { pythonRepr } from "../os/text.ts";
import type { Answer } from "./answer.ts";
import { detailsOf } from "./session.ts";

/** Its state in the lists and in /health. */
export const ISLAND = "missing";
const NOT_FOUND = 127;

/** What only its command can tell. Null stands for the usual number, and Infinity is one, too. */
export type IslandQuestion =
  | { readonly what: "usage" }
  | { readonly what: "earlier"; readonly limit: number | null }
  | { readonly what: "find"; readonly q: string; readonly timeout: number | null }
  | { readonly what: "tasks"; readonly pending: boolean }
  /** The digits as somebody has written them: paihuo has no maximum of its own here. */
  | { readonly what: "inbox"; readonly limit: string | null };

export class Island {
  readonly #stderr: string;

  constructor(home: string) {
    const path = expandUser("~/.vibe-island/bin/island", home);
    this.#stderr = `[Errno 2] No such file or directory: ${pythonRepr(path)}`;
  }

  /** For everything that only its command can do. */
  command(): Answer {
    return { status: 200, body: { exit_code: NOT_FOUND, stdout: "", stderr: this.#stderr } };
  }

  /** For /show with a sid that is none of ours. */
  show(): Answer {
    const { status, body } = this.command();
    return { status, body: { ...body, ...detailsOf(undefined) } };
  }

  conclusion(): Answer {
    const none = { exit_code: NOT_FOUND, found: false, result: "", stderr: this.#stderr };
    return { status: 200, body: { ...none, ...detailsOf(undefined) } };
  }
}
