/** Whether paihuo is there. It needs no key, so it says nothing but numbers. */

import { ISLAND } from "../core/core.ts";
import type { Core } from "../core/core.ts";
import { VERSION } from "../version.ts";
import { reply } from "./reply.ts";
import type { Reply } from "./reply.ts";

/** What has no step yet counts as not set up, whatever the folder has. */
const LATER = { grokbot: 0, gemini: 0, doubao: 0, plugins: 0, nodes: 0 };

export async function health(core: Core): Promise<Reply> {
  const { acp, cli, a2a } = await core.counts();
  const targets = { island: null, acp, cli, a2a, ...LATER };
  return reply(200, { status: "ok", version: VERSION, targets, island: ISLAND });
}
