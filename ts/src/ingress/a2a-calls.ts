/**
 * The calls of A2A: which method asks the Core for what, and what is wrong with the others.
 *
 * Both versions in use are spoken, 1.0 and 0.3. The name of the method tells them apart, and the
 * answer has the form of the question.
 */

import { A2A_CODES, A2A_STATES, A2aError, envelope, isA2aVersion, wrongField } from "../core/core.ts";
import type { Caller, Core, TaskPlace } from "../core/core.ts";
import { createdSeconds } from "../os/clock.ts";
import { traceOf } from "../os/errors.ts";
import { Float, JsonError, isJsonList, isJsonObject, isTruthy, parseOpenJson, wellFormed, writeJson } from "../os/json.ts";
import type { JsonObject, JsonValue, Writable } from "../os/json.ts";
import { firstCharacters, strictText, strip } from "../os/text.ts";
import { taskIn } from "./a2a-task.ts";
import { optionsIn } from "./start.ts";
import { WrongValue } from "./values.ts";

const NAME_MAX = 100;
const [PAGE, PAGE_MAX] = [50, 100];
const CONTEXT = /^[!-~]{1,256}$/;
type Reason = readonly [A2aError["reason"], string];
const NO_STREAM: Reason = ["UNSUPPORTED_OPERATION", "Streaming is not supported; use SendMessage and GetTask"];
const NO_PUSH: Reason = ["PUSH_NOTIFICATION_NOT_SUPPORTED", "Push notifications are not supported; use GetTask"];
const NO_CARD = "There is no extended Agent Card";

export interface Call {
  /** An `acp:` or `cli:` target of this machine. */
  readonly target: string;
  readonly body: Buffer;
  /** Of the body, as the client says; "" if it says nothing. */
  readonly type: string;
  /** Of A2A, the same. */
  readonly version: string;
}

interface Asked {
  readonly core: Core;
  readonly caller: Caller;
  readonly target: string;
  readonly params: JsonObject;
  /** Whether it is a method of 0.3. */
  readonly isOld: boolean;
}

/** An A2aError if there is no result. */
type Method = (asked: Asked) => Promise<Writable>;

const METHODS: ReadonlyMap<string, Method> = new Map<string, Method>([
  ["SendMessage", send], ["message/send", send], ["GetTask", get], ["tasks/get", get], ["CancelTask", cancel], ["tasks/cancel", cancel], ["ListTasks", list],
]);
const REFUSED: ReadonlyMap<string, Reason> = new Map<string, Reason>([
  ["SendStreamingMessage", NO_STREAM], ["message/stream", NO_STREAM], ["SubscribeToTask", NO_STREAM], ["tasks/resubscribe", NO_STREAM],
  ["CreateTaskPushNotificationConfig", NO_PUSH], ["tasks/pushNotificationConfig/set", NO_PUSH],
  ["GetTaskPushNotificationConfig", NO_PUSH], ["tasks/pushNotificationConfig/get", NO_PUSH],
  ["ListTaskPushNotificationConfigs", NO_PUSH], ["tasks/pushNotificationConfig/list", NO_PUSH],
  ["DeleteTaskPushNotificationConfig", NO_PUSH], ["tasks/pushNotificationConfig/delete", NO_PUSH],
  ["GetExtendedAgentCard", ["UNSUPPORTED_OPERATION", NO_CARD]],
  ["agent/getAuthenticatedExtendedCard", ["EXTENDED_AGENT_CARD_NOT_CONFIGURED", NO_CARD]],
]);

/**
 * The answer to one call, as text. An unexpected error becomes one too, and `say` gets the rest of
 * it. Only that the client has left comes through.
 */
export async function answerTo(core: Core, caller: Caller, { target, body, type, version }: Call, say: (line: string) => void): Promise<string> {
  let id: JsonValue = null;
  try {
    const call = callIn(body, type);
    id = idIn(call);
    return writeJson(envelope(id, { result: await resultOf(core, caller, target, call, version) }));
  } catch (error) {
    if (caller.gone.aborted && error === caller.gone.reason) throw error;
    if (!(error instanceof A2aError)) say(traceOf(error));
    return writeJson(envelope(id, { error: errorFrom(error instanceof A2aError ? error : new A2aError("INTERNAL_ERROR", "Internal error")) }));
  }
}

function errorFrom({ reason, message, violation }: A2aError): Writable {
  const code = A2A_CODES[reason];
  const details = violation !== null
    ? { "@type": "type.googleapis.com/google.rpc.BadRequest", fieldViolations: [violation] }
    : { "@type": "type.googleapis.com/google.rpc.ErrorInfo", reason, domain: "a2a-protocol.org" };
  // Those of JSON-RPC itself need no more words.
  return violation !== null || code > -32100 ? { code, message, data: [details] } : { code, message };
}

/** The JSON object in a body. */
function callIn(body: Buffer, type: string): JsonObject {
  const kind = strip(type.split(";", 1)[0] ?? "").toLowerCase();
  if (kind !== "" && kind !== "application/json" && !kind.endsWith("+json")) throw new A2aError("CONTENT_TYPE_NOT_SUPPORTED", "Content-Type must be application/json");
  const call = jsonIn(body);
  if (!isJsonObject(call)) throw new A2aError("INVALID_REQUEST", "The request must be one JSON-RPC object");
  return call;
}

function jsonIn(body: Buffer): JsonValue {
  const text = strictText(body);
  try {
    if (text !== null) return parseOpenJson(text);
  } catch (error) {
    if (!(error instanceof JsonError)) throw error;
  }
  throw new A2aError("PARSE_ERROR", "Invalid JSON payload");
}

function idIn(call: JsonObject): JsonValue {
  const id = call.get("id") ?? null;
  const isGood = id === null || ["string", "number", "bigint"].includes(typeof id) || (id instanceof Float && Number.isFinite(id.value));
  if (!isGood) throw new A2aError("INVALID_REQUEST", "id must be a string, a number or null");
  return id;
}

async function resultOf(core: Core, caller: Caller, target: string, call: JsonObject, version: string): Promise<Writable> {
  const [name, params] = [call.get("method"), call.get("params") ?? new Map()];
  if (call.get("jsonrpc") !== "2.0" || typeof name !== "string") throw new A2aError("INVALID_REQUEST", 'The request needs "jsonrpc": "2.0" and a method');
  if (version !== "" && !isA2aVersion(version)) throw new A2aError("VERSION_NOT_SUPPORTED", "This A2A version is not supported; use 1.0 or 0.3");
  const refused = REFUSED.get(name);
  if (refused !== undefined) throw new A2aError(...refused);
  const method = METHODS.get(name);
  if (method === undefined) throw new A2aError("METHOD_NOT_FOUND", `Method not found: ${firstCharacters(name, NAME_MAX)}`);
  if (!isJsonObject(params)) throw wrongField("params", "must be a JSON object");
  return method({ core, caller, target, params, isOld: name.includes("/") });
}

async function send({ core, caller, target, params, isOld }: Asked): Promise<Writable> {
  const message = needed(params, "message", "object");
  needed(message, "message.messageId", "string");
  if (!["ROLE_USER", "user"].includes(needed(message, "message.role", "string"))) throw wrongField("message.role", "must be ROLE_USER");
  const text = textIn(message);
  const config = fieldIn(params, "configuration", "object") ?? new Map();
  checkHistory(config, "configuration.historyLength");
  if (isTruthy(config.get("taskPushNotificationConfig")) || isTruthy(config.get("pushNotificationConfig"))) throw new A2aError(...NO_PUSH);
  const isWaiting = isOld ? fieldIn(config, "configuration.blocking", "boolean") !== false : fieldIn(config, "configuration.returnImmediately", "boolean") !== true;
  const options = ownOptions(params);
  const [context, task] = [fieldIn(message, "message.contextId", "string") || null, fieldIn(message, "message.taskId", "string") || null];
  if (context !== null && !CONTEXT.test(context)) throw wrongField("message.contextId", "must be 1 to 256 ASCII characters without spaces");
  const tasks = await core.clientTasks(caller);
  const found = taskIn(isOld, await tasks.send(caller, { target, text, ...options, context, task, isWaiting }));
  return isOld ? found : { task: found };
}

async function get({ core, caller, target, params, isOld }: Asked): Promise<Writable> {
  const id = needed(params, "id", "string");
  checkHistory(params, "historyLength");
  return taskIn(isOld, await (await core.clientTasks(caller)).get(target, id));
}

async function cancel({ core, caller, target, params, isOld }: Asked): Promise<Writable> {
  const id = needed(params, "id", "string");
  return taskIn(isOld, await (await core.clientTasks(caller)).cancel(target, id));
}

async function list({ core, caller, target, params }: Asked): Promise<Writable> {
  const [context, status] = [fieldIn(params, "contextId", "string") || null, fieldIn(params, "status", "string") || null];
  const state = A2A_STATES.find((name) => status === `TASK_STATE_${name.toUpperCase()}`) ?? null;
  if (status !== null && state === null) throw wrongField("status", "must be a TASK_STATE_ name");
  const time = fieldIn(params, "statusTimestampAfter", "string") || null;
  const since = createdSeconds(time);
  if (time !== null && since === null) throw wrongField("statusTimestampAfter", "must be an ISO 8601 time");
  const size = Number(fieldIn(params, "pageSize", "integer") ?? PAGE);
  if (size < 1 || size > PAGE_MAX) throw wrongField("pageSize", `must be from 1 to ${PAGE_MAX}`);
  checkHistory(params, "historyLength");
  const withTexts = fieldIn(params, "includeArtifacts", "boolean") === true;
  const after = placeIn(fieldIn(params, "pageToken", "string") ?? "");
  const { tasks, last, count } = await (await core.clientTasks(caller)).list({ target, context, state, since, size, after, withTexts });
  const nextPageToken = last === null ? "" : `${last.changed}/${last.id}`;
  return { tasks: tasks.map((task) => taskIn(false, task)), nextPageToken, pageSize: size, totalSize: count };
}

/** A token names the last task of the page before. */
function placeIn(token: string): TaskPlace | null {
  if (token === "") return null;
  const [changed = ""] = token.split("/", 1);
  const id = token.slice(changed.length + 1);
  if (createdSeconds(changed) === null || id === "") throw wrongField("pageToken", "is not one that ListTasks returned");
  return { changed, id };
}

/** paihuo can pass on nothing but text. */
function textIn(message: JsonObject): string {
  const texts = needed(message, "message.parts", "array").map((part) => {
    const kinds = ["text", "raw", "url", "data", "file"].filter((kind) => isJsonObject(part) && (part.get(kind) ?? null) !== null);
    if (!isJsonObject(part) || kinds.length !== 1) throw wrongField("message.parts", "must hold objects with one content each");
    if (kinds[0] !== "text") throw new A2aError("CONTENT_TYPE_NOT_SUPPORTED", "Only text parts are supported");
    return fieldIn(part, "message.parts.text", "string") ?? "";
  });
  const text = texts.join("\n").toWellFormed();
  if (strip(text) === "") throw wrongField("message.parts", "must hold some text");
  return text;
}

/** What only paihuo knows, with the names and the words of /start. */
function ownOptions(params: JsonObject): ReturnType<typeof optionsIn> {
  const more = fieldIn(params, "metadata", "object") ?? new Map();
  const own = fieldIn(more, "metadata.paihuo", "object") ?? new Map<string, JsonValue>();
  try {
    return optionsIn((name) => {
      const value = own.get(name);
      return value === undefined ? undefined : wellFormed(value);
    });
  } catch (error) {
    if (!(error instanceof WrongValue)) throw error;
    const [name = ""] = error.message.split(" ", 1);
    throw wrongField(`metadata.paihuo.${name}`, error.message.slice(name.length + 1));
  }
}

/** paihuo keeps no prompts, so there is never a history to give. */
function checkHistory(data: JsonObject, path: string): void {
  if ((fieldIn(data, path, "integer") ?? 0) < 0) throw wrongField(path, "must not be negative");
}

interface Kinds {
  readonly string: string;
  readonly boolean: boolean;
  readonly integer: number | bigint;
  readonly object: JsonObject;
  readonly array: readonly JsonValue[];
}

const IS: { readonly [K in keyof Kinds]: (value: JsonValue) => value is Kinds[K] } = {
  string: (value) => typeof value === "string",
  boolean: (value) => typeof value === "boolean",
  integer: (value) => typeof value === "number" || typeof value === "bigint",
  object: isJsonObject,
  array: isJsonList,
};

/** The field at the end of `path`, or null if it is missing or null. */
function fieldIn<K extends keyof Kinds>(data: JsonObject, path: string, kind: K): Kinds[K] | null {
  const value = data.get(path.slice(path.lastIndexOf(".") + 1)) ?? null;
  if (value !== null && !IS[kind](value)) throw wrongField(path, `must be a JSON ${kind}`);
  return value;
}

/** The same for one that has to be there, and not empty. */
function needed<K extends keyof Kinds>(data: JsonObject, path: string, kind: K): Kinds[K] {
  const value = data.get(path.slice(path.lastIndexOf(".") + 1)) ?? null;
  if (value === null || !IS[kind](value) || !isTruthy(value)) throw wrongField(path, `must be a non-empty JSON ${kind}`);
  return value;
}
