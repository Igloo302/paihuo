/** The routes: which request asks the Core for what, and what is wrong with the others. */

import type { Answer, Caller, Core, IslandQuestion } from "../core/core.ts";
import { isJsonObject } from "../os/json.ts";
import type { JsonObject } from "../os/json.ts";
import { isDigits, pythonRepr, strip } from "../os/text.ts";
import { queryFields, splitTarget } from "../os/url.ts";
import { a2aCall, a2aCard } from "./a2a-server.ts";
import { callerOf } from "./admit.ts";
import type { Key } from "./admit.ts";
import { health } from "./health.ts";
import { MCP_PATHS, mcpDelete, mcpGet, mcpPost } from "./mcp.ts";
import { jsonIn, notYet, refuse, reply } from "./reply.ts";
import type { Handler, Reply, Request } from "./reply.ts";

/** A field of a query as it was written, "" if it is missing. The first one counts. */
type Query = (name: string) => string;
type Get = (core: Core, caller: Caller, query: Query) => Promise<Reply>;
type Post = (core: Core, caller: Caller, sid: string) => Promise<Answer>;

const GETS: ReadonlyMap<string, Get> = new Map<string, Get>([
  ["/targets", async (core, caller) => given(await core.targets(caller))],
  ["/sessions", async (core, caller) => given(await core.sessions(caller))],
  ["/pending", async (core, caller) => given(await core.pending(caller))],
  ["/show", show],
  ["/wait", async () => notYet("/wait")],
  ["/usage", (core, caller) => island(core, caller, { what: "usage" })],
  ["/tasks", (core, caller, query) => island(core, caller, { what: "tasks", pending: isYes(query("pending")) })],
  ["/earlier", earlier],
  ["/inbox", inbox],
  ["/find", find],
]);
/** What only needs a sid. */
const POSTS: ReadonlyMap<string, Post> = new Map<string, Post>([
  ["/archive", (core, caller, sid) => core.archive(caller, sid)],
  ["/resume", (core, caller, sid) => core.resume(caller, "resume", sid)],
  ["/restart", (core, caller, sid) => core.resume(caller, "restart", sid)],
]);
const LATER: readonly string[] = ["/start", "/send", "/stop"];

export function routes(core: Core, key: Key): Handler {
  return async (request) => {
    const { path, query } = splitTarget(request.target);
    const hasKey = key.opens(request.header("Authorization"));
    switch (request.method) {
      case "GET":
        if (path === "/health") return health(core);
        if (path.startsWith("/a2a/") || path.startsWith("/.well-known/")) return a2aCard(core, path);
        return hasKey ? get(core, request, path, query) : unauthorized();
      case "POST":
        return hasKey ? post(core, request, path) : unauthorized();
      case "DELETE":
        if (hasKey && MCP_PATHS.includes(path)) return mcpDelete(request);
        break;
      case "PUT":
      case "PATCH":
        break;
      default:
        return refuse(501, `Unsupported method (${pythonRepr(request.method)})`);
    }
    return hasKey || path === "/health" ? refuse(405, "method not allowed") : unauthorized();
  };
}

function unauthorized(): Reply {
  return refuse(401, "unauthorized", { "WWW-Authenticate": "Bearer" });
}

function given({ status, body }: Answer): Reply {
  return reply(status, body);
}

async function get(core: Core, request: Request, path: string, query: string): Promise<Reply> {
  if (MCP_PATHS.includes(path)) return mcpGet(request);
  const fields = queryFields(query);
  const route = GETS.get(path);
  if (route === undefined) return refuse(404, "not found");
  return route(core, callerOf(request), (name) => fields.get(name)?.[0] ?? "");
}

async function post(core: Core, request: Request, path: string): Promise<Reply> {
  if (path.startsWith("/a2a/")) return a2aCall(core, path, request);
  if (MCP_PATHS.includes(path)) return mcpPost(request);
  const fields = fieldsIn(await request.body());
  if (fields === null) return refuse(400, "invalid json");
  if (path === "/transcript") return given(await core.transcript(callerOf(request), fields));
  if (LATER.includes(path)) return notYet(path);
  const route = POSTS.get(path);
  if (route === undefined) return refuse(404, "not found");
  const sid = fields.get("sid");
  if (typeof sid !== "string" || strip(sid) === "") return refuse(400, "sid required");
  return given(await route(core, callerOf(request), sid.toWellFormed()));
}

/** The fields in a body; an empty one has none. Null if it is no JSON object, or too large. */
function fieldsIn(raw: Buffer | null): JsonObject | null {
  if (raw === null) return null;
  const found = raw.length === 0 ? new Map() : jsonIn(raw);
  return isJsonObject(found) ? found : null;
}

async function show(core: Core, caller: Caller, query: Query): Promise<Reply> {
  const sid = strip(query("sid"));
  if (sid === "") return refuse(400, "sid required");
  const problem = numberProblem(query, "limit", 0) ?? numberProblem(query, "offset", 0);
  if (problem !== null) return problem;
  const page = { limit: numberIn(query, "limit"), offset: numberIn(query, "offset") ?? 0 };
  return given(await core.show(caller, { sid, ...page, extract: strip(query("extract")) }));
}

async function island(core: Core, caller: Caller, question: IslandQuestion): Promise<Reply> {
  return given(await core.island(caller, question));
}

async function earlier(core: Core, caller: Caller, query: Query): Promise<Reply> {
  const question = { what: "earlier", limit: numberIn(query, "limit") } as const;
  return numberProblem(query, "limit", 1) ?? island(core, caller, question);
}

async function inbox(core: Core, caller: Caller, query: Query): Promise<Reply> {
  const question = { what: "inbox", limit: strip(query("limit")) || null } as const;
  return numberProblem(query, "limit", 0) ?? island(core, caller, question);
}

async function find(core: Core, caller: Caller, query: Query): Promise<Reply> {
  const q = query("q");
  if (strip(q) === "") return refuse(400, "q required");
  const question = { what: "find", q, timeout: numberIn(query, "timeout") } as const;
  return numberProblem(query, "timeout", 1) ?? island(core, caller, question);
}

/** What is wrong with a number in a query; null if it is fine or not there. */
function numberProblem(query: Query, name: string, least: number): Reply | null {
  const raw = strip(query(name));
  if (raw === "") return null;
  if (!isDigits(raw)) return refuse(400, `${name} must be an integer`);
  return Number(raw) < least ? refuse(400, `${name} must be >= ${least}`) : null;
}

/** Null if it is not there. Ask for its problems first. */
function numberIn(query: Query, name: string): number | null {
  const raw = strip(query(name));
  return raw === "" ? null : Number(raw);
}

/** Whether somebody says yes to a switch. */
function isYes(text: string): boolean {
  return ["1", "true", "yes"].includes(strip(text).toLowerCase());
}
