/**
 * What both sides of A2A have in common, whether paihuo asks or is asked.
 *
 * Two versions of the protocol are in use: 1.0 and 0.3. They have other names for the methods and
 * the states, and a text of 0.3 says that it is one.
 */

import type { JsonValue, Writable } from "../os/json.ts";

/** The states of a task, as we write them. */
export const A2A_STATES = ["submitted", "working", "input_required", "auth_required", "completed", "failed", "canceled", "rejected"] as const;
export type A2aState = (typeof A2A_STATES)[number];
/** Those after which nothing happens to a task any more. */
export const A2A_ENDS: readonly A2aState[] = ["completed", "failed", "rejected", "canceled"];

export const A2A_CODES = {
  PARSE_ERROR: -32700,
  INVALID_REQUEST: -32600,
  METHOD_NOT_FOUND: -32601,
  INVALID_PARAMS: -32602,
  INTERNAL_ERROR: -32603,
  TASK_NOT_FOUND: -32001,
  TASK_NOT_CANCELABLE: -32002,
  PUSH_NOTIFICATION_NOT_SUPPORTED: -32003,
  UNSUPPORTED_OPERATION: -32004,
  CONTENT_TYPE_NOT_SUPPORTED: -32005,
  EXTENDED_AGENT_CARD_NOT_CONFIGURED: -32007,
  VERSION_NOT_SUPPORTED: -32009,
} as const;

/** Why a client gets no result, in words for it. The `violation` tells a program which field is wrong. */
export class A2aError extends Error {
  override readonly name = "A2aError";
  readonly reason: keyof typeof A2A_CODES;
  readonly violation: { readonly field: string; readonly description: string } | null;

  constructor(reason: keyof typeof A2A_CODES, message: string, violation: A2aError["violation"] = null) {
    super(message);
    this.reason = reason;
    this.violation = violation;
  }
}

/** The error for a field that has no meaning, such as "must be a JSON string". */
export function wrongField(field: string, description: string): A2aError {
  return new A2aError("INVALID_PARAMS", `Invalid params: ${field} ${description}`, { field, description });
}

/** The names in 1.0, and in 0.3. That has no list of tasks. */
export const A2A_OLD_METHODS = { SendMessage: "message/send", GetTask: "tasks/get", CancelTask: "tasks/cancel" } as const;

/** Its two numbers, and maybe a third one that does not count. */
const VERSION = /^(?:0\.3|1\.[0-9]+)(?:\.[0-9]+)?$/;

/** Whether we speak a version that somebody names. */
export function isA2aVersion(version: string): boolean {
  return VERSION.test(version);
}

/** The parts of a message or an artifact that is one text. */
export function textParts(text: string, isOld: boolean): readonly { readonly [field: string]: string }[] {
  return [isOld ? { kind: "text", text } : { text }];
}

/** A request or an answer of JSON-RPC. */
export function envelope(id: JsonValue, fields: { readonly [name: string]: Writable }): { readonly [name: string]: Writable } {
  return { jsonrpc: "2.0", id, ...fields };
}
