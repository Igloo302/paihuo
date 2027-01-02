/** The entry for MCP: Streamable HTTP with one JSON body for each request, and without sessions. */

import type { Caller, Core } from "../core/core.ts";
import { Pieces } from "../os/clock.ts";
import { isJsonList, isJsonObject, wellFormed } from "../os/json.ts";
import type { Writable } from "../os/json.ts";
import { isOwnPage } from "./admit.ts";
import { VERSIONS, answerTo } from "./mcp-calls.ts";
import { INVALID_REQUEST, PARSE_ERROR, jsonIn, refuse, refuseCall, reply } from "./reply.ts";
import type { Reply, Request } from "./reply.ts";

export const MCP_PATHS: readonly string[] = ["/mcp", "/mcp/"];

/** The answer to a web page of another site; null for everybody else. */
function refusedPage(request: Request): Reply | null {
  if ((request.headers?.("Origin").length ?? 0) > 1) return refuseCall(403, INVALID_REQUEST, "Origin not allowed");
  if (isOwnPage(request.header("Origin"), request.header("Host"))) return null;
  return refuseCall(403, INVALID_REQUEST, "Origin not allowed");
}

export function mcpGet(request: Request, caller: Caller): Reply {
  const headers = { Allow: "POST, DELETE" };
  const refused = refusedPage(request);
  if (refused !== null) return refused;
  if (caller.may !== "all") return refuseCall(403, INVALID_REQUEST, "not allowed");
  return refuse(405, "SSE stream not supported on GET; use POST /mcp", headers);
}

/** Would end a session, but there are none. */
export function mcpDelete(request: Request, caller: Caller): Reply {
  const refused = refusedPage(request);
  if (refused !== null) return refused;
  if (caller.may !== "all") return refuseCall(403, INVALID_REQUEST, "not allowed");
  return { status: 204, headers: {}, text: null };
}

/** `say` takes a line for stderr. */
export async function mcpPost(core: Core, caller: Caller, request: Request, say: (line: string) => void): Promise<Reply> {
  const refused = refusedPage(request);
  if (refused !== null) return refused;
  if (caller.may !== "all") return refuseCall(403, INVALID_REQUEST, "not allowed");
  const raw = await request.body();
  if (raw === null) return refuseCall(413, INVALID_REQUEST, "Body too large");
  if (raw.length === 0) return refuseCall(400, PARSE_ERROR, "Empty or incomplete body");
  const given = jsonIn(raw);
  if (given === undefined) return refuseCall(400, PARSE_ERROR, "Parse error");
  const message = wellFormed(given);
  // A newer client may name its own version until initialize has told it ours.
  const isFirst = isJsonObject(message) && message.get("method") === "initialize";
  const version = request.header("MCP-Protocol-Version");
  if (!isFirst && version !== null && !VERSIONS.some((known) => known === version)) {
    const problem = `Unsupported MCP-Protocol-Version; supported: ${VERSIONS.join(", ")}`;
    return refuseCall(400, INVALID_REQUEST, problem);
  }
  const isList = isJsonList(message);
  if (isList ? message.length === 0 : !isJsonObject(message)) return refuseCall(400, INVALID_REQUEST, "Invalid Request");
  const answers: Writable[] = [];
  const pieces = new Pieces(); // It may have thousands.
  // One after the other: a list may start something, wait for it and show it.
  for (const one of isList ? message : [message]) {
    const answer = await answerTo(one, core, caller, say);
    if (answer !== null) answers.push(answer);
    if (pieces.isLong) await pieces.pause();
  }
  const [first] = answers;
  if (first === undefined) return { status: 202, headers: { "Content-Length": "0" }, text: null };
  return reply(200, isList ? answers : first);
}
