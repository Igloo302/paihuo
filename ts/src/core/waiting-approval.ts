/**
 * Section 9.1: a turn waits for a person outside the router. Plugins report it on tool_call
 * `_meta.paihuo.waiting`; the router never approves anything.
 */

import { isJsonObject } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { firstCharacters, oneLine } from "../os/text.ts";
import type { Entry, Fields } from "./frozen.ts";
import { frozen } from "./frozen.ts";

export const ACTIVITY = "waiting_approval";
export const ATTENTION = "approval-required";
const REASONS = new Set(["permission_prompt", "login_required", "captcha", "other"]);
const MESSAGE_MAX = 300;
const TOOL_KINDS: readonly (JsonValue | undefined)[] = ["tool_call", "tool_call_update"];
const TOOL_IS_OVER: readonly (JsonValue | undefined)[] = ["completed", "failed"];

export interface WaitingShown {
  readonly reason: string;
  readonly message: string;
}

export function normalizeReason(raw: JsonValue | undefined): string {
  const word = typeof raw === "string" ? raw.trim() : "";
  return REASONS.has(word) ? word : "other";
}

export function normalizeMessage(raw: JsonValue | undefined): string | null {
  if (typeof raw !== "string" || oneLine(raw) === "") return null;
  return firstCharacters(oneLine(raw), MESSAGE_MAX);
}

function waitingInMeta(meta: JsonValue | undefined): WaitingShown | null {
  if (!isJsonObject(meta)) return null;
  const paihuo = meta.get("paihuo");
  if (!isJsonObject(paihuo)) return null;
  const waiting = paihuo.get("waiting");
  if (!isJsonObject(waiting)) return null;
  const message = normalizeMessage(waiting.get("message"));
  return message === null ? null : { reason: normalizeReason(waiting.get("reason")), message };
}

function waitingOn(update: JsonObject): WaitingShown | null {
  return waitingInMeta(update.get("_meta"));
}

export function waitingFields(shown: WaitingShown): Fields {
  const waiting = frozen(new Map([["reason", shown.reason], ["message", shown.message]]));
  return { activity: ACTIVITY, attention: ATTENTION, waiting };
}

export function clearWaitingFields(): Fields {
  return { activity: "processing", attention: "" };
}

export function messageOfEntry(entry: Entry | undefined): string {
  const waiting = entry?.get("waiting");
  if (!isJsonObject(waiting)) return "";
  return normalizeMessage(waiting.get("message")) ?? "";
}

export function timeoutResult(message: string): string {
  const words = message === "" ? "approval required" : message;
  return `FAIL needs_approval: ${firstCharacters(words, MESSAGE_MAX)}`;
}

/** Tracks open tool calls that count as waiting for a person. */
export class WaitingTracker {
  readonly #open = new Map<string, WaitingShown>();
  #shown: WaitingShown | null = null;

  /** Fields for the store, or null if nothing changed. */
  hear(update: JsonObject, enabled: boolean): Fields | null {
    if (!enabled || !TOOL_KINDS.includes(update.get("sessionUpdate"))) return null;
    const id = update.get("toolCallId");
    if (typeof id !== "string" || id === "") return null;
    if (update.get("sessionUpdate") === "tool_call") {
      const waiting = waitingOn(update);
      if (waiting !== null) this.#open.set(id, waiting);
    } else if (TOOL_IS_OVER.includes(update.get("status"))) this.#open.delete(id);
    const newest = this.#last();
    if (newest === null) return this.#shown === null ? null : this.#apply(null);
    return this.#apply(newest);
  }

  reset(): void {
    this.#open.clear();
    this.#shown = null;
  }

  #last(): WaitingShown | null {
    let found: WaitingShown | null = null;
    for (const shown of this.#open.values()) found = shown;
    return found;
  }

  #apply(newest: WaitingShown | null): Fields | null {
    const same = newest !== null && this.#shown !== null && newest.reason === this.#shown.reason && newest.message === this.#shown.message;
    if (newest === null && this.#shown === null) return null;
    if (same) return null;
    this.#shown = newest;
    return newest === null ? clearWaitingFields() : waitingFields(newest);
  }
}