/** The messages of MCP, one at a time: what a client says, and what the tools answer. */

import type { Answer, Caller, Core } from "../core/core.ts";
import { traceOf } from "../os/errors.ts";
import { JsonError, isJsonObject, parseJson, writeJson } from "../os/json.ts";
import type { JsonObject, JsonValue, Writable } from "../os/json.ts";
import { VERSION } from "../version.ts";
import { health } from "./health.ts";
import { MCP_TOOLS } from "./mcp-tools.ts";
import { TOOL_WAIT_SEC, islandQuestion, sendQuestion, showQuestion, sidIn, waitInArguments } from "./questions.ts";
import type { Fields } from "./questions.ts";
import { INVALID_REQUEST, refusedCall } from "./reply.ts";
import { start } from "./start.ts";
import { WrongValue } from "./values.ts";

/** The newest one first: it is for clients that ask for one that we do not know. */
export const VERSIONS = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"] as const;
const [NEWEST] = VERSIONS;
const METHOD_NOT_FOUND = -32601;
const INVALID_PARAMS = -32602;
const INTERNAL_ERROR = -32603;
/** Of the lists and objects in an answer that a tool takes apart. */
const DEPTH_MAX = 100;
/** Their exit code is that of Vibe Island, and our own rows are there anyway. */
const LISTS: readonly string[] = ["targets", "sessions", "pending"];
/** What these say is told as it is. */
const ACTS: readonly string[] = ["start", "send", "stop"];

/** Why there is no result, for the client and not for the model. */
class CallError extends Error {
  readonly code: number;

  constructor(code: number, message: string) {
    super(message);
    this.code = code;
  }
}

/**
 * The answer to one message, or null if it wants none. An unexpected error becomes one too, and
 * `say` gets the rest of it. Only that the client has left comes through.
 */
export async function answerTo(
  message: JsonValue,
  core: Core,
  caller: Caller,
  say: (line: string) => void,
): Promise<Writable | null> {
  if (!isJsonObject(message) || message.get("jsonrpc") !== "2.0") return refusedCall(INVALID_REQUEST, "Invalid Request");
  const [id, method] = [message.get("id") ?? null, message.get("method")];
  // A response, although we never ask the client anything.
  if (!message.has("method") && (message.has("result") || message.has("error"))) return null;
  if (typeof method !== "string") return refusedCall(INVALID_REQUEST, "Invalid Request", id);
  if (!message.has("id")) return null;
  try {
    return { jsonrpc: "2.0", id, result: await resultOf(method, message.get("params") ?? new Map(), core, caller) };
  } catch (error) {
    if (error instanceof CallError) return refusedCall(error.code, error.message, id);
    if (caller.gone.aborted && error === caller.gone.reason) throw error;
    say(traceOf(error));
    return refusedCall(INTERNAL_ERROR, "Internal error", id);
  }
}

async function resultOf(method: string, params: JsonValue, core: Core, caller: Caller): Promise<Writable> {
  switch (method) {
    case "initialize": {
      const asked = isJsonObject(params) ? params.get("protocolVersion") : null;
      const protocolVersion = VERSIONS.find((version) => version === asked) ?? NEWEST;
      return { protocolVersion, capabilities: { tools: { listChanged: false } }, serverInfo: { name: "paihuo", version: VERSION } };
    }
    case "ping":
      return {};
    case "tools/list":
      return { tools: MCP_TOOLS };
    case "tools/call":
      if (!isJsonObject(params)) throw new CallError(INVALID_PARAMS, "Invalid params");
      return callTool(params, core, caller);
    default:
      throw new CallError(METHOD_NOT_FOUND, `Method not found: ${method}`);
  }
}

async function callTool(params: JsonObject, core: Core, caller: Caller): Promise<Writable> {
  const [name, args] = [params.get("name"), params.get("arguments") ?? new Map()];
  if (typeof name !== "string" || name === "") throw new CallError(INVALID_PARAMS, "Tool name required");
  if (!isJsonObject(args)) throw new CallError(INVALID_PARAMS, "arguments must be an object");
  const { status, body } = await answerOf(name, args, core, caller);
  const hasFailed = status >= 400 || (!LISTS.includes(name) && Boolean(body["error"] || body["exit_code"]));
  const told = hasFailed || ACTS.includes(name) ? body : unwrapped(body);
  return { content: [{ type: "text", text: writeJson(told) }], isError: hasFailed };
}

/** What the route of the same name would answer. */
async function answerOf(name: string, args: JsonObject, core: Core, caller: Caller): Promise<Answer> {
  const fields: Fields = (field) => args.get(field);
  try {
    switch (name) {
      case "targets":
      case "sessions":
      case "pending":
        return await core[name](caller);
      case "start":
        return await start(core, caller, fields, TOOL_WAIT_SEC);
      case "send":
        return await core.send(caller, sendQuestion(fields));
      case "stop":
        return await core.stop(caller, sidIn(fields));
      case "wait":
        return await core.wait(caller, waitInArguments(args));
      case "show":
        return await showAnswer(fields, core, caller);
      case "archive":
        return await core.archive(caller, sidIn(fields));
      case "resume":
      case "restart":
        return await core.resume(caller, name, sidIn(fields));
      case "health":
        return await health(core);
    }
    const question = islandQuestion(name, fields);
    if (question !== null) return await core.island(caller, question);
  } catch (error) {
    if (error instanceof WrongValue) return { status: 400, body: { error: error.message } };
    throw error;
  }
  throw new CallError(INVALID_PARAMS, `Unknown tool: ${name}`);
}

/** Here paihuo.py names a wrong `extract` before an unknown sid, unless that is on a node. */
async function showAnswer(fields: Fields, core: Core, caller: Caller): Promise<Answer> {
  const question = showQuestion(fields);
  const answer = await core.show(caller, question);
  const isWrong = question.extract !== "" && question.extract !== "result" && answer.status !== 410;
  return isWrong ? { status: 400, body: { error: "extract must be result" } } : answer;
}

/** The JSON object in `stdout`, together with the fields next to it. */
function unwrapped(body: Answer["body"]): Writable {
  const { exit_code: _code, stdout, stderr, ...notes } = body;
  const data = typeof stdout === "string" ? objectIn(stdout) : null;
  if (data === null) return body;
  const more = Object.entries({ ...(stderr ? { stderr } : {}), ...notes }).filter(([, value]) => value !== undefined);
  return new Map<string, Writable>([...data, ...(more as [string, Writable][])]);
}

function objectIn(text: string): JsonObject | null {
  try {
    const value = parseJson(text, DEPTH_MAX);
    return isJsonObject(value) ? value : null;
  } catch (error) {
    if (error instanceof JsonError) return null;
    throw error;
  }
}
