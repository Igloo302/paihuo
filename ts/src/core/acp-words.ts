/**
 * The words of ACP, the Agent Client Protocol: what the messages of an agent mean, and what it is
 * answered. Plugins speak it too, see docs/plugins.md.
 *
 * Nothing here starts, reads or writes anything. The messages are those of others: any field may
 * be missing or of another type, and then it means what it means in paihuo.py.
 */

import { asNumber, isJsonList, isJsonObject, isTruthy, pythonJsonIn, pythonStr, writeJson } from "../os/json.ts";
import type { JsonObject, JsonValue, Writable } from "../os/json.ts";
import { firstCharacters, resultOf, strip } from "../os/text.ts";
import type { Fields } from "./frozen.ts";

/** The version of ACP that we speak. */
export const ACP_VERSION = 1;
const NEEDS_LOGIN = -32000;
const NOT_FOUND = -32002;
const NO_METHOD = -32601;
/** Some agents say that of a session that they do not have. */
const BAD_PARAMETER = -32602;
const ALLOWED = ["allow_once", "allow_always"];
const REFUSED = ["reject_once", "reject_always"];
/** The agent did not come to its own end, and says so instead of a conclusion. */
export const CUT_SHORT: readonly JsonValue[] = ["refusal", "max_tokens", "max_turn_requests"];
const PREVIEW_MAX = 80;
/** Levels of a message. Python 3.9 can read about as many, and 3.14 far more, but our stack has an end. */
export const DEPTH_MAX = 1000;

/** Whether an agent may change something, if it asks. */
export type Permission = "work" | "readonly";
/** A method that opens an old conversation, without the "session/" before it. */
export type Way = "resume" | "load";

/** An agent has answered with an error. Its session can still be used. */
export class AcpError extends Error {
  override readonly name = "AcpError";
  readonly #code: number | null;

  constructor(error: JsonValue) {
    const field = (name: string): JsonValue => (isJsonObject(error) ? (error.get(name) ?? null) : name === "message" ? error : null);
    const [code, data] = [field("code"), field("data")];
    const more = isTruthy(data) ? ` ${writeJson(data)}` : "";
    super(`acp error ${pythonStr(code)}: ${pythonStr(field("message"))}${more}`.toWellFormed());
    this.#code = asNumber(code);
  }

  get needsLogin(): boolean {
    return this.#code === NEEDS_LOGIN;
  }

  /** As an answer to a way: the agent does not know the method, but maybe another one. */
  get isUnknown(): boolean {
    return this.#code === NO_METHOD;
  }

  /** The same: another try cannot help, the conversation is gone. */
  get isLost(): boolean {
    return [NOT_FOUND, NO_METHOD, BAD_PARAMETER].includes(this.#code ?? 0);
  }
}

/** An answer has not come in time, or the agent has not read what it was asked. */
export class LateError extends Error {
  override readonly name = "LateError";
}

/** What is wrong with the version in the answer to `initialize`, or null. */
export function versionProblem(info: JsonValue): string | null {
  const version = isJsonObject(info) && info.has("protocolVersion") ? (info.get("protocolVersion") ?? null) : ACP_VERSION;
  if (asNumber(version) === ACP_VERSION || version === true) return null;
  return `agent wants ACP protocol version ${pythonStr(version)}, not ${ACP_VERSION}`;
}

/** How an agent can open an old conversation, as it says in the same answer; the better way first. */
export function waysIn(info: JsonValue): readonly Way[] {
  const can = isJsonObject(info) ? info.get("agentCapabilities") : null;
  if (!isJsonObject(can)) return [];
  const more = can.get("sessionCapabilities");
  const resume = isJsonObject(more) ? (more.get("resume") ?? null) : null;
  // An object means yes, even an empty one.
  const canResume = resume !== null && resume !== false && asNumber(resume) !== 0;
  return [...(canResume ? (["resume"] as const) : []), ...(can.get("loadSession") === true ? (["load"] as const) : [])];
}

/** An error, and below it the `authMethods` of the agent: how somebody can log in. */
export function loginWords(error: AcpError, methods: readonly JsonValue[]): string {
  const hints = methods.filter(isJsonObject).map((method) => {
    const about = method.get("description");
    return `${pythonStr(method.get("name") ?? null)}: ${pythonStr((isTruthy(about) ? about : method.get("id")) ?? null)}`;
  });
  return [error.message, ...hints].join("\n");
}

/** The message in a line, or null: an agent may print anything else, too. JsonError if nobody can follow it. */
export function messageIn(line: Buffer): JsonObject | null {
  const text = strip(line.toString("utf8"));
  if (!text.startsWith("{") || !text.endsWith("}")) return null; // Most of the rest is told without a look inside.
  const found = pythonJsonIn(text, DEPTH_MAX);
  return isJsonObject(found) ? found : null;
}

/** The id of the option that fits, or null if there is none. */
export function optionFor(options: JsonValue | undefined, permission: Permission): string | null {
  const all = isJsonList(options) ? options.filter(isJsonObject) : [];
  for (const kind of permission === "work" ? ALLOWED : REFUSED) {
    for (const option of all) {
      const id = option.get("optionId");
      if (option.get("kind") === kind && typeof id === "string" && id !== "") return id;
    }
  }
  return null;
}

/** The answer to a message that asks for something; null if it does not. Without a `permission` nothing is allowed. */
export function replyTo(message: JsonObject, permission: Permission | null): Writable | null {
  const [method, id, params] = [message.get("method"), message.get("id") ?? null, message.get("params")];
  if (!isTruthy(method) || id === null) return null;
  // What clients may have to offer, such as files, we do not have.
  if (method !== "session/request_permission") return { jsonrpc: "2.0", id, error: { code: NO_METHOD, message: "method not found" } };
  const chosen = permission === null ? null : optionFor(isJsonObject(params) ? params.get("options") : null, permission);
  const outcome = chosen === null ? { outcome: "cancelled" } : { outcome: "selected", optionId: chosen };
  return { jsonrpc: "2.0", id, result: { outcome } };
}

/** What the entry of a session has to say about a turn that the agent has ended itself. `log` is what it has said. */
export function endOfTurn(answer: JsonValue, log: string): Fields {
  const reason = isJsonObject(answer) ? (answer.get("stopReason") ?? null) : null;
  const cut = CUT_SHORT.includes(reason) ? `FAIL ${reason}` : "";
  return {
    activity: reason === "cancelled" ? "done" : "waiting_for_input",
    preview: firstCharacters(log, PREVIEW_MAX),
    result: resultOf(log) ?? cut,
  };
}
