/**
 * How the agent of a session is started, and how it comes to its conversation: a new one, or an
 * old one that it has kept itself.
 */

import { sleep } from "../os/clock.ts";
import type { Clock } from "../os/clock.ts";
import { isJsonObject } from "../os/json.ts";
import type { Writable } from "../os/json.ts";
import { AcpAgent, EXITED } from "./acp-agent.ts";
import type { AcpAgentParts, AcpHost } from "./acp-agent.ts";
import { isOfPlugin } from "./acp-jobs.ts";
import type { Job } from "./acp-jobs.ts";
import { AcpError } from "./acp-words.ts";
import type { Way } from "./acp-words.ts";
import { agentVariables, pluginVariables } from "./agent-variables.ts";
import type { VariablesParts } from "./agent-variables.ts";
import { HandedFiles } from "./handed-files.ts";
import type { Logs } from "./logs.ts";

/** For each of the first two steps of an agent. */
export const START_MS = 30_000;
/** For an old conversation. */
export const REOPEN_MS = 45_000;
/** An agent that has opened one may still repeat it. It is done when nothing has come for so long. */
const QUIET_MS = 300;

/** The agent does not have the conversation any more, or cannot open any. Another try would not help. */
export class LostError extends Error {
  override readonly name = "LostError";
}

export interface OpeningParts extends AcpAgentParts, VariablesParts {
  readonly logs: Logs;
}

/** Fails with the reason if it cannot start, or if it has been called off until then. */
export async function startAgent(
  parts: OpeningParts,
  sid: string,
  { target, folder }: Job,
  host: AcpHost,
  isCalledOff: () => boolean,
): Promise<AcpAgent> {
  const { logs } = parts;
  const env = await (isOfPlugin(target) ? pluginVariables(parts, target.env) : agentVariables(parts));
  await logs.prepare();
  if (isOfPlugin(target) && target.files) await logs.prepareFiles(sid);
  if (isCalledOff()) throw new Error("session was stopped before it started");
  const { cmd, args } = target;
  const agent = await AcpAgent.start(parts, { cmd, args, folder, env, errors: logs.errors(sid) }, host);
  if (isCalledOff()) {
    await agent.kill();
    throw new Error("session was stopped before it started");
  }
  return agent;
}

/** What the agent has to know to open a conversation. `files` is where a plugin may hand back files. */
export function placeFor({ target, folder }: Job, files: string): { readonly [name: string]: Writable } {
  const place = { cwd: folder, mcpServers: [] };
  if (!isOfPlugin(target)) return place;
  return { ...place, _meta: { paihuo: { ...target.told, ...(target.files ? { files } : {}) } } };
}

/** The list for the files of the next turn; null for an agent that hands back none. */
export function filesFor({ logs, say }: OpeningParts, sid: string, job: Job | null): HandedFiles | null {
  if (job === null || !isOfPlugin(job.target) || !job.target.files) return null;
  return new HandedFiles(logs.files(sid), () => say(`${sid}: a file of the plugin is not listed`));
}

/** Returns the id that the agent has given the new conversation. */
export async function openNew(agent: AcpAgent, place: Writable): Promise<string> {
  const answer = await agent.request("session/new", place, START_MS);
  const id = isJsonObject(answer) ? answer.get("sessionId") : null;
  if (typeof id !== "string") throw new Error("session/new missing sessionId");
  return id;
}

/** Opens an old one in one of the ways that the agent knows, until `end` by the clock at most. */
export async function openAgain(
  agent: AcpAgent,
  ways: readonly Way[],
  clock: Clock,
  place: { readonly [name: string]: Writable },
  { conversation, end }: { readonly conversation: string; readonly end: number },
): Promise<void> {
  const last = Math.min(end, clock.now() + REOPEN_MS);
  let problem: AcpError | null = null;
  for (const way of ways) {
    const method = `session/${way}`;
    try {
      await agent.request(method, { ...place, sessionId: conversation }, last - clock.now());
      return await untilQuiet(agent, clock, method, last);
    } catch (error) {
      if (!(error instanceof AcpError)) throw error;
      problem = error;
      if (!error.isUnknown) break; // The other way is only for an agent that does not know this one.
    }
  }
  throw problem?.isLost === false ? problem : new LostError("the agent does not have the conversation");
}

/** Some agents answer first, and send the old conversation after that. */
async function untilQuiet(agent: AcpAgent, clock: Clock, method: string, last: number): Promise<void> {
  for (;;) {
    const left = agent.heardAt + QUIET_MS - clock.now();
    if (agent.isGone) throw new Error(EXITED);
    if (left <= 0) return;
    if (clock.now() >= last) throw new Error(`${method} does not come to an end`);
    await sleep(clock, Math.min(left, last - clock.now()));
  }
}
