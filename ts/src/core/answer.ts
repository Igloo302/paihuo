/**
 * The border between what is done and how a request gets in.
 *
 * HTTP, MCP and A2A make a Caller of what they know about who asks, call the same methods of the
 * Core, and put its Answer into their own form. So they cannot drift apart.
 */

import type { Writable } from "../os/json.ts";

/** Characters of an error, for an answer or an entry. */
export const WORDS_MAX = 6000;

/** Who asks. Nobody behind this border ever sees what it was made from. */
export interface Caller {
  /** Another paihuo asks. It gets only what is on this machine, and nothing is passed on. */
  readonly hop: boolean;
  /** An agent in the cloud must not get everything, only its own inbox or one file. */
  readonly may: "all" | { readonly inbox: string } | { readonly artifact: string };
  /** The name that a proxy we trust has given, if there is one. */
  readonly name?: string;
  /** Aborted as soon as nobody waits for the answer any more. */
  readonly gone: AbortSignal;
}

/** The status is one of SPEC.md, section 7, also where the answer does not go out over HTTP. */
export interface Answer {
  readonly status: number;
  readonly body: Body;
}
export type Body = { readonly [name: string]: Writable | undefined };

export function refusal(status: number, error: string): Answer {
  return { status, body: { error } };
}

/** For whoever comes too late, or waits for something that nobody will tell any more. */
export const STOPPING = refusal(503, "paihuo is stopping");

/** Tells which fields of a task are of no use to its target, if it has the task. */
export function withIgnored<T extends string>(answer: Answer, task: Readonly<Record<T, string | null>>, unused: readonly T[]): Answer {
  const ignored = unused.filter((name) => task[name] !== null);
  if (ignored.length === 0 || !("sid" in answer.body)) return answer;
  return { status: answer.status, body: { ...answer.body, ignored } };
}

/** Until the step comes that brings it. */
export function laterAnswer(what: string): Answer {
  return refusal(501, `${what} is not in the TypeScript version of paihuo yet`);
}
