/** The routes: which request asks the Core for what, and what is wrong with the others. */

import type { Answer, Caller, Core } from "../core/core.ts";
import { statusSnapshotWritable } from "../core/core.ts";
import { isJsonObject, wellFormed, writeJson } from "../os/json.ts";
import type { JsonObject } from "../os/json.ts";
import { pythonRepr, strip } from "../os/text.ts";
import { queryFields, splitTarget } from "../os/url.ts";
import { a2aCall, a2aCard } from "./a2a-server.ts";
import { isOwnPage } from "./admit.ts";
import { health } from "./health.ts";
import { MCP_PATHS, mcpDelete, mcpGet, mcpPost } from "./mcp.ts";
import { WAIT_SEC, islandQuestion, sendQuestion, showQuestion, sidIn, waitInQuery } from "./questions.ts";
import type { Fields } from "./questions.ts";
import { INVALID_REQUEST, jsonIn, refuse, refuseCall, reply } from "./reply.ts";
import type { Handler, Reply, Request } from "./reply.ts";
import { start } from "./start.ts";
import type { AuthDecision, Authenticator } from "./transport.ts";
import { WrongValue } from "./values.ts";

/** What a route asks for. It throws a WrongValue if that has no meaning. */
type Route = (core: Core, caller: Caller, fields: Fields, query: string) => Promise<Answer>;

const GETS: ReadonlyMap<string, Route> = new Map<string, Route>([
  ["/targets", (core, caller) => core.targets(caller)],
  ["/sessions", (core, caller) => core.sessions(caller)],
  ["/pending", (core, caller) => core.pending(caller)],
  ["/show", (core, caller, fields) => core.show(caller, showQuestion(fields))],
  ["/wait", (core, caller, _fields, query) => core.wait(caller, waitInQuery(query))],
]);
const POSTS: ReadonlyMap<string, Route> = new Map<string, Route>([
  ["/start", (core, caller, fields) => start(core, caller, fields, WAIT_SEC)],
  ["/send", (core, caller, fields) => core.send(caller, sendQuestion(fields))],
  ["/stop", (core, caller, fields) => core.stop(caller, sidIn(fields))],
  ["/archive", (core, caller, fields) => core.archive(caller, sidIn(fields))],
  ["/open", (core, caller, fields) => core.open(caller, sidIn(fields))],
  ["/resume", (core, caller, fields) => core.resume(caller, "resume", sidIn(fields))],
  ["/restart", (core, caller, fields) => core.resume(caller, "restart", sidIn(fields))],
  ["/pause", async (core, caller, fields) => {
    const paused = fields("paused");
    if (paused !== undefined && typeof paused !== "boolean") return { status: 400, body: { error: "paused must be a boolean" } };
    return core.setPaused(caller, paused ?? true);
  }],
  ["/unpause", async (core, caller) => core.setPaused(caller, false)],
]);

/** `say` takes a line for stderr. */
export function routes(core: Core, auth: Authenticator, say: (line: string) => void): Handler {
  return async (request) => {
    const { path, query } = splitTarget(request.target);
    switch (request.method) {
      case "GET": {
        if (path === "/health") return given(await health(core));
        if (path.startsWith("/a2a/") || path.startsWith("/.well-known/")) return a2aCard(core, path, request);
        const decision = auth.authenticate(request, path);
        return decision.allowed ? get(core, decision.caller, request, path, query) : denied(decision, path);
      }
      case "POST": {
        const decision = auth.authenticate(request, path);
        return decision.allowed ? post(core, decision.caller, request, path, query, say) : denied(decision, path);
      }
      case "DELETE": {
        if (path === "/health") return refuse(405, "method not allowed");
        const decision = auth.authenticate(request, path);
        if (!decision.allowed) return denied(decision, path);
        return MCP_PATHS.includes(path) ? mcpDelete(request, decision.caller) : refuse(405, "method not allowed");
      }
      case "PUT":
      case "PATCH": {
        if (path === "/health") return refuse(405, "method not allowed");
        const decision = auth.authenticate(request, path);
        return decision.allowed ? refuse(405, "method not allowed") : denied(decision, path);
      }
      default:
        return refuse(501, `Unsupported method (${pythonRepr(request.method)})`);
    }
  };
}

function denied(decision: Extract<AuthDecision, { readonly allowed: false }>, path: string): Reply {
  const raw = decision.status;
  const status = typeof raw === "number" && Number.isInteger(raw) && raw >= 400 && raw <= 599 ? raw : 401;
  const error = decision.error ?? (status === 403 ? "forbidden" : "unauthorized");
  const givenHeaders = decision.headers ?? {};
  const hasWwwAuth = Object.keys(givenHeaders).some((name) => name.toLowerCase() === "www-authenticate");
  const headers: Reply["headers"] =
    status === 401 && !hasWwwAuth ? { "WWW-Authenticate": "Bearer", ...givenHeaders } : givenHeaders;
  if (status === 403 && MCP_PATHS.includes(path)) return refuseCall(403, INVALID_REQUEST, error, headers);
  return refuse(status, error, headers);
}

function given({ status, body }: Answer): Reply {
  return reply(status, body);
}

/** What comes of a question. One without a meaning is refused. */
async function answerTo(ask: () => Promise<Answer>): Promise<Reply> {
  try {
    return given(await ask());
  } catch (error) {
    if (error instanceof WrongValue) return refuse(400, error.message);
    throw error;
  }
}

async function get(core: Core, caller: Caller, request: Request, path: string, query: string): Promise<Reply> {
  if (MCP_PATHS.includes(path)) return mcpGet(request, caller);
  const all = queryFields(query);
  const fields: Fields = (name) => {
    const first = all.get(name)?.[0] ?? "";
    return name === "q" ? first : strip(first); // What somebody searches for may begin with a space.
  };
  if (path === "/events") return events(core, caller, request, fields);
  if (caller.may !== "all") return refuse(403, "not allowed");
  return answerTo(async () => {
    const route = GETS.get(path);
    if (route !== undefined) return route(core, caller, fields, query);
    const question = islandQuestion(path.slice(1), fields);
    if (question !== null) return core.island(caller, question);
    return { status: 404, body: { error: "not found" } };
  });
}

function events(core: Core, caller: Caller, request: Request, fields: Fields): Reply {
  if ((request.headers?.("Origin").length ?? 0) > 1 || !isOwnPage(request.header("Origin"), request.header("Host"))) {
    return refuse(403, "Origin not allowed");
  }
  if (caller.may !== "all") return refuse(403, "not allowed");
  const onceValue = fields("once");
  const once = typeof onceValue === "string" && ["1", "true", "yes"].includes(onceValue.toLowerCase());
  const headers = {
    "Content-Type": "text/event-stream; charset=utf-8",
    "Cache-Control": "no-cache",
    "Connection": "close",
    "X-Accel-Buffering": "no",
  };
  return {
    status: 200,
    headers,
    text: null,
    stream: async (write, gone) => {
      if (!(await core.awaitOpened()) || gone.aborted) return;
      const send = async (chunk: string): Promise<boolean> => Promise.resolve(write(chunk));
      let lastSeq = 0;
      let wake: (() => void) | null = null;
      const pending: { event: { readonly seq: number; readonly reason: string } | null } = { event: null };
      const unlisten = core.onControlEvent((seq, reason) => {
        pending.event = { seq, reason };
        wake?.();
      });
      const onAbort = (): void => { wake?.(); };
      gone.addEventListener("abort", onAbort, { once: true });
      core.ending.addEventListener("abort", onAbort, { once: true });
      const pushStatus = async (reason: string): Promise<number | null> => {
        const snapshot = core.eventsSnapshot(reason);
        if (!(await send(`event: status\ndata: ${writeJson(statusSnapshotWritable(snapshot))}\n\n`))) return null;
        return snapshot.seq;
      };
      try {
        const snapshotSeq = await pushStatus("snapshot");
        if (snapshotSeq === null) return;
        lastSeq = snapshotSeq;
        if (once) return;
        while (!gone.aborted && !core.ending.aborted) {
          if (pending.event === null) {
            await new Promise<void>((resolve) => {
              const timer = setTimeout(() => { wake = null; resolve(); }, core.sseKeepaliveMs);
              wake = () => { clearTimeout(timer); wake = null; resolve(); };
            });
          }
          if (gone.aborted || core.ending.aborted) break;
          const next = pending.event;
          pending.event = null;
          if (next !== null) {
            if (next.seq > lastSeq) {
              lastSeq = next.seq;
              if ((await pushStatus(next.reason)) === null) break;
            }
          } else if (!(await send(": keepalive\n\n"))) break;
        }
      } finally {
        unlisten();
        gone.removeEventListener("abort", onAbort);
        core.ending.removeEventListener("abort", onAbort);
      }
    },
  };
}

async function post(core: Core, caller: Caller, request: Request, path: string, query: string, say: (line: string) => void): Promise<Reply> {
  if (MCP_PATHS.includes(path)) return mcpPost(core, caller, request, say);
  if (caller.may !== "all") return refuse(403, "not allowed");
  if (path.startsWith("/a2a/")) return a2aCall(core, caller, path, query, request, say);
  const body = objectIn(await request.body());
  if (body === null) return refuse(400, "invalid json");
  if (path === "/transcript") return given(await core.transcript(caller, body));
  const route = POSTS.get(path);
  if (route === undefined) return refuse(404, "not found");
  const fields: Fields = (name) => {
    const value = body.get(name);
    return value === undefined ? undefined : wellFormed(value);
  };
  return answerTo(() => route(core, caller, fields, ""));
}

/** The fields in a body; an empty one has none. Null if it is no JSON object, or too large. */
function objectIn(raw: Buffer | null): JsonObject | null {
  if (raw === null) return null;
  const found = raw.length === 0 ? new Map() : jsonIn(raw);
  return isJsonObject(found) ? found : null;
}
