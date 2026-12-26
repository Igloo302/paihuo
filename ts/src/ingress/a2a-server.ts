/** The entry for A2A: each acp: and cli: target has an address of its own. The rest comes later. */

import type { Core } from "../core/core.ts";
import { unquote } from "../os/url.ts";
import { BODY_MAX, notYet, refuse, refuseCall } from "./reply.ts";
import type { Reply, Request } from "./reply.ts";

const CALL_ENDS = ["", "/"];
const CARD_ENDS = [...CALL_ENDS, "/.well-known/agent-card.json", "/.well-known/agent.json"];
const INVALID_REQUEST = -32600;

/** The public description of one target. It needs no key. */
export async function a2aCard(core: Core, path: string): Promise<Reply> {
  return (await isTarget(core, path, CARD_ENDS)) ? notYet("/a2a") : unknown();
}

export async function a2aCall(core: Core, path: string, request: Request): Promise<Reply> {
  if (!(await isTarget(core, path, CALL_ENDS))) return unknown();
  const body = await request.body();
  if (body !== null) return notYet("/a2a");
  return refuseCall(413, INVALID_REQUEST, `The request is larger than ${BODY_MAX} bytes`);
}

function unknown(): Reply {
  return refuse(404, "unknown A2A target: use /a2a/acp:<name>/ or /a2a/cli:<name>/");
}

/** Whether /a2a/<target><end> names a target of this machine, with one of these ends. */
async function isTarget(core: Core, path: string, ends: readonly string[]): Promise<boolean> {
  const [, name = "", end = ""] = /^\/a2a\/([^/]*)(.*)$/s.exec(path) ?? [];
  return ends.includes(end) && (await core.hasAgent(unquote(name)));
}
