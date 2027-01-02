/** What goes in and out of a route, whatever carries it. */

import { JsonError, parsePythonJson, writeJson } from "../os/json.ts";
import type { JsonValue, Writable } from "../os/json.ts";
import { strictText } from "../os/text.ts";

/** Of a body, in bytes. */
export const BODY_MAX = 1_000_000;
/** Codes of JSON-RPC. */
export const INVALID_REQUEST = -32600;
export const PARSE_ERROR = -32700;

export interface Request {
  readonly method: string;
  /** What it asks for, as it came. For its parts see splitTarget(). */
  readonly target: string;
  /** Of this machine, at which it has come in. */
  readonly port: number;
  /** Aborted as soon as nobody waits for the answer any more. */
  readonly gone: AbortSignal;
  /** The first header with this name. Null if there is none. */
  header(name: string): string | null;
  /** All header values with this name (case-insensitive), in wire order. */
  headers?(name: string): readonly string[];
  /**
   * The whole body, to be asked for once; null if it is too large, or was announced so (even if
   * the client disconnects early before body() is called). Of a non-oversized body that is cut off
   * it is what has come, and nothing if it came in chunks: then there is no telling what is
   * missing. Ask for it before you wait for anything else: of a non-oversized body cut off before
   * that, there is nothing either. An error if the client takes too long; let it through.
   */
  body(): Promise<Buffer | null>;
}

export interface Reply {
  readonly status: number;
  /** Next to those that every answer has. */
  readonly headers: Readonly<Record<string, string>>;
  /** JSON as text, or null for an answer without a body. */
  readonly text: string | null;
  /**
   * The text of an answer that may take its time; then `text` is null. If it is not there soon, the
   * answer begins without it, with spaces: many clients give up if they read nothing for some
   * seconds, and there may be white space before JSON.
   */
  readonly later?: Promise<string>;
  /** Optional long-lived response stream (used by GET /events SSE). */
  readonly stream?: (write: (chunk: string) => boolean | Promise<boolean>, gone: AbortSignal) => Promise<void>;
}

export type Handler = (request: Request) => Promise<Reply>;

export function reply(status: number, body: Writable, headers: Reply["headers"] = {}): Reply {
  return { status, headers, text: writeJson(body) };
}

export function refuse(status: number, error: string, headers: Reply["headers"] = {}): Reply {
  return reply(status, { error }, headers);
}

/** For a request that belongs to no message of JSON-RPC, or to none that could be read. */
export function refuseCall(status: number, code: number, message: string, headers: Reply["headers"] = {}): Reply {
  return reply(status, refusedCall(code, message), headers);
}

/** An answer of JSON-RPC that says what is wrong with a message. */
export function refusedCall(code: number, message: string, id: JsonValue = null): Writable {
  return { jsonrpc: "2.0", id, error: { code, message } };
}

/** The value in a body, or undefined if that is no JSON in UTF-8. */
export function jsonIn(raw: Buffer): JsonValue | undefined {
  const text = strictText(raw);
  try {
    return text === null ? undefined : parsePythonJson(text);
  } catch (error) {
    if (error instanceof JsonError) return undefined;
    throw error;
  }
}
