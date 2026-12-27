/** Whether paihuo is there. It needs no key, so it says nothing but numbers. */

import { ISLAND } from "../core/core.ts";
import type { Answer, Core } from "../core/core.ts";
import { VERSION } from "../version.ts";

/** What has no step yet counts as not set up, whatever the folder has. */
const BRIDGES = { grokbot: 0, gemini: 0, doubao: 0 };
const NODES = 0;

export async function health(core: Core): Promise<Answer> {
  const { acp, cli, a2a, plugins } = await core.counts();
  const targets = { island: null, acp, cli, a2a, ...BRIDGES, plugins, nodes: NODES };
  return { status: 200, body: { status: "ok", version: VERSION, targets, island: ISLAND } };
}
