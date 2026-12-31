/** A question in JSON to another program, such as a node or an A2A agent, with the token that lets us in. */

import { ask } from "./http-client.ts";
import type { Answer, Question, Surroundings } from "./http-client.ts";
import { writeJson } from "./json.ts";
import type { Writable } from "./json.ts";

export interface JsonQuestion extends Omit<Question, "method" | "headers" | "body"> {
  /** Goes out in a POST. Without it, it is a GET. */
  readonly body?: Writable;
  /** Of printable characters only. Null if nobody wants one. */
  readonly token: string | null;
  /** Who asks, such as "paihuo/1.0". */
  readonly from: string;
  /** What else stands in the head of the request, by name. */
  readonly more?: Readonly<Record<string, string>>;
}

/** The answer, whatever its status. HttpError if there is none. */
export function askJson({ body, token, from, more = {}, ...question }: JsonQuestion, by: Surroundings = {}): Promise<Answer> {
  const own = token === null ? {} : { Authorization: `Bearer ${token}` };
  const headers = { Accept: "application/json", "User-Agent": from, ...more, ...own };
  if (body === undefined) return ask({ ...question, method: "GET", headers }, by);
  const post = { method: "POST", headers: { ...headers, "Content-Type": "application/json" }, body: Buffer.from(writeJson(body)) } as const;
  return ask({ ...question, ...post }, by);
}
