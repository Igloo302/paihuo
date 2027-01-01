/** Whether paihuo is there. It needs no key, so it says nothing but numbers, and whether Vibe Island can be used. */

import { HINT } from "../core/core.ts";
import type { Answer, Core } from "../core/core.ts";
import { VERSION } from "../version.ts";

export async function health(core: Core): Promise<Answer> {
  const [{ state, count }, { acp, cli, a2a, plugins, nodes }] = await Promise.all([core.islandState(), core.counts()]);
  const targets = { island: count, acp, cli, a2a, plugins, nodes };
  const body = { status: "ok", version: VERSION, targets, island: state, paused: core.isPaused === true };
  return { status: 200, body: state === "not_running" ? { ...body, hint: HINT } : body };
}
