/** The entry for MCP: Streamable HTTP with one JSON body for each request. The tools come later. */

import { isJsonList, isJsonObject } from "../os/json.ts";
import { isOwnPage } from "./admit.ts";
import { jsonIn, notYet, refuse, refuseCall } from "./reply.ts";
import type { Reply, Request } from "./reply.ts";

export const MCP_PATHS: readonly string[] = ["/mcp", "/mcp/"];
const VERSIONS: readonly string[] = ["2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05"];
const INVALID_REQUEST = -32600;
const PARSE_ERROR = -32700;

/** The answer to a web page of another site; null for everybody else. */
function refusedPage(request: Request): Reply | null {
  if (isOwnPage(request.header("Origin"), request.header("Host"))) return null;
  return refuseCall(403, INVALID_REQUEST, "Origin not allowed");
}

export function mcpGet(request: Request): Reply {
  const headers = { Allow: "POST, DELETE" };
  return refusedPage(request) ?? refuse(405, "SSE stream not supported on GET; use POST /mcp", headers);
}

/** Would end a session, but there are none. */
export function mcpDelete(request: Request): Reply {
  return refusedPage(request) ?? { status: 204, headers: {}, text: null };
}

export async function mcpPost(request: Request): Promise<Reply> {
  const raw = await request.body();
  const refused = refusedPage(request);
  if (refused !== null) return refused;
  if (raw === null) return refuseCall(413, INVALID_REQUEST, "Body too large");
  if (raw.length === 0) return refuseCall(400, PARSE_ERROR, "Empty or incomplete body");
  const message = jsonIn(raw);
  if (message === undefined) return refuseCall(400, PARSE_ERROR, "Parse error");
  // A newer client may name its own version until initialize has told it ours.
  const isFirst = isJsonObject(message) && message.get("method") === "initialize";
  const version = request.header("MCP-Protocol-Version");
  if (!isFirst && version !== null && !VERSIONS.includes(version)) {
    const problem = `Unsupported MCP-Protocol-Version; supported: ${VERSIONS.join(", ")}`;
    return refuseCall(400, INVALID_REQUEST, problem);
  }
  const isCall = isJsonObject(message) || (isJsonList(message) && message.length > 0);
  return isCall ? notYet("/mcp") : refuseCall(400, INVALID_REQUEST, "Invalid Request");
}
