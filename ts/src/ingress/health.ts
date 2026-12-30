/** Whether paihuo is there. It needs no key, so it says nothing but numbers, and whether Vibe Island can be used. */

import { HINT } from "../core/core.ts";
import type { Answer, Core } from "../core/core.ts";
import { VERSION } from "../version.ts";

/** What has no step yet counts as not set up, whatever the folder has. */
const BRIDGES = { grokbot: 0, gemini: 0, doubao: 0 };
const NODES = 0;

export async function health(core: Core): Promise<Answer> {
  const [{ state, count }, { acp, cli, a2a, plugins }] = await Promise.all([core.islandState(), core.counts()]);
  const targets = { island: count, acp, cli, a2a, ...BRIDGES, plugins, nodes: NODES };
  const body = { status: "ok", version: VERSION, targets, island: state };
  return { status: 200, body: state === "not_running" ? { ...body, hint: HINT } : body };
}
