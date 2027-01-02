/**
 * The entry for A2A: each acp: and cli: target of this machine has a card and an address of its own.
 *
 * A call is one message of JSON-RPC, and its answer is always a 200: what is wrong with it is said
 * in the answer. Streams and push notifications are not there.
 */

import type { Caller, Core } from "../core/core.ts";
import { queryFields, unquote } from "../os/url.ts";
import { answerTo } from "./a2a-calls.ts";
import { cardReply } from "./a2a-card.ts";
import { BODY_MAX, INVALID_REQUEST, refuse, refuseCall } from "./reply.ts";
import type { Reply, Request } from "./reply.ts";

const CALL_ENDS = ["", "/"];
const CARD_ENDS = [...CALL_ENDS, "/.well-known/agent-card.json", "/.well-known/agent.json"];

/** The public description of one target. It needs no key. */
export async function a2aCard(core: Core, path: string, request: Request): Promise<Reply> {
  const target = targetIn(path, CARD_ENDS);
  const agent = await core.agent(target);
  return agent === null ? unknown() : cardReply(target, agent.remembers, request);
}

/** `say` takes a line for stderr. */
export async function a2aCall(
  core: Core,
  caller: Caller,
  path: string,
  query: string,
  request: Request,
  say: (line: string) => void,
): Promise<Reply> {
  if (caller.may !== "all") return refuse(403, "not allowed");
  const body = await request.body();
  const target = targetIn(path, CALL_ENDS);
  if ((await core.agent(target)) === null) return unknown();
  if (body === null) return refuseCall(413, INVALID_REQUEST, `The request is larger than ${BODY_MAX} bytes`);
  const version = request.header("A2A-Version") || queryFields(query).get("A2A-Version")?.[0] || "";
  const call = { target, body, type: request.header("Content-Type") ?? "", version };
  return { status: 200, headers: {}, text: null, later: answerTo(core, caller, call, say) };
}

function unknown(): Reply {
  return refuse(404, "unknown A2A target: use /a2a/acp:<name>/ or /a2a/cli:<name>/");
}

/** The target in /a2a/<target><end>, if it has one of these ends; else "", which none is called. */
function targetIn(path: string, ends: readonly string[]): string {
  const [, name = "", end = ""] = /^\/a2a\/([^/]*)(.*)$/s.exec(path) ?? [];
  return ends.includes(end) ? unquote(name) : "";
}
