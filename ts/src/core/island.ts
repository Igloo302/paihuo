/**
 * What Vibe Island would have to answer. There is no bridge to it yet, so the answers are those
 * of a machine that does not have it, also if it is there.
 */

import { existsSync } from "node:fs";

import { writeJson } from "../os/json.ts";
import type { JsonObject } from "../os/json.ts";
import { expandUser } from "../os/paths.ts";
import { pythonRepr } from "../os/text.ts";
import { laterAnswer } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { detailsOf } from "./session.ts";
import type { Row } from "./session.ts";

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
  readonly #path: string;
  readonly #stderr: string;

  constructor(home: string) {
    this.#path = expandUser("~/.vibe-island/bin/island", home);
    this.#stderr = `[Errno 2] No such file or directory: ${pythonRepr(this.#path)}`;
  }

  /** For what somebody wants it to do. If it is there, nobody may think that it has failed. */
  act(what: string): Answer {
    return existsSync(this.#path) ? laterAnswer(`${what} for Vibe Island`) : this.command();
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

  /** For a wait: only its list of sessions tells what they do, and without that there is no answer. */
  sessions(): Answer {
    return { status: 502, body: { error: "sessions failed", stderr: this.#stderr } };
  }

  conclusion(): Answer {
    const none = { exit_code: NOT_FOUND, found: false, result: "", stderr: this.#stderr };
    return { status: 200, body: { ...none, ...detailsOf(undefined) } };
  }
}

/** An answer with lists has the state of Vibe Island next to them. */
export function listOf(lists: { readonly [name: string]: readonly (Row | JsonObject)[] }): Answer {
  return { status: 200, body: { exit_code: 0, stdout: writeJson(lists), stderr: "", island: ISLAND } };
}
