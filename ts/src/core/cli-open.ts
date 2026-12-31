/**
 * Runs a target's configured `open` command for a `cli:` session inside a pseudo-terminal.
 */

import { isTruthy } from "../os/json.ts";
import { isLocked } from "../os/lock.ts";
import { runInTerminal } from "../os/terminal.ts";
import { strip } from "../os/text.ts";
import { agentVariables } from "./agent-variables.ts";
import { refusal } from "./answer.ts";
import type { Answer, Caller } from "./answer.ts";
import type { RunParts } from "./cli-run.ts";
import type { Cli } from "./cli.ts";
import type { Folders } from "./folders.ts";
import type { Entry } from "./frozen.ts";
import type { NodeSessions } from "./node-sessions.ts";
import { sessionOf } from "./session.ts";
import type { Store } from "./store.ts";
import type { CliTarget } from "./targets.ts";

export const OPENED = "opened in the app of the agent: go on there";
export const OPEN_SEC = 20;
export const STOP_OPEN_SEC = 2; // Matches A2A_LAST_ANSWER_SEC in paihuo.py.

export interface OpenParts extends RunParts {
  readonly folders: Folders;
}

/** Runs the `open` command for a session currently marked as opening. */
export async function openInQueue(
  parts: OpenParts,
  sid: string,
  target: CliTarget,
  conversationOf: (entry: Entry | undefined) => Promise<string | null>,
  stopSignal: AbortSignal,
): Promise<Answer> {
  const { store, logs, folders } = parts;
  if (await isLocked(logs.output(sid))) return refusal(409, "cli turn in progress");
  const session = await conversationOf(store.get(sid));
  if (session === null) return refusal(410, "cli session expired");
  const place = await folders.forNextTurn(store.get(sid)?.get("folder"));
  if (place.refusal !== null) return place.refusal;
  const entry = store.get(sid);
  if (entry === undefined || isTruthy(entry.get("removed"))) return refusal(404, "sid not found");
  const before = isTruthy(entry.get("opened"));
  // Mark first: if paihuo stops unexpectedly mid-command, the app may already have the conversation.
  await store.record(sid, "progress", { opened: true });
  const cmd = (target.conversation?.open ?? []).map((word) => word.replaceAll("{id}", () => session));
  const env = await agentVariables(parts);
  const outcome = await runInTerminal(cmd, {
    cwd: place.folder,
    env,
    timeoutSec: OPEN_SEC,
    stopSec: STOP_OPEN_SEC,
    stopSignal,
  });
  if (outcome.kind === "timeout") {
    return { status: 504, body: { exit_code: 124, stdout: "", stderr: outcome.output, error: "timeout" } };
  }
  const code = outcome.kind === "exit" ? outcome.code : 127;
  let output = outcome.kind === "exit" ? outcome.output : `\`open\` in cli-targets.json cannot start: ${outcome.error}`;
  if (code !== 0 && strip(output) === "") {
    output = `\`open\` ended with exit code ${code} and said nothing`;
  }
  if (code !== 0 && !before) {
    await store.recordWithout(sid, "progress", ["opened"]);
  }
  return { status: 200, body: { exit_code: code, stdout: "", stderr: code !== 0 ? output : "" } };
}

/** Forwards `/open` to a node, rewriting a missing endpoint error into an upgrade hint. */
export async function openOnNode(caller: Caller, nodes: NodeSessions, asked: string): Promise<Answer | null> {
  const answer = await nodes.post(caller, "/open", asked);
  if (answer?.status === 404 && answer.body["error"] === "not found") {
    return { status: 404, body: { ...answer.body, error: "node has no /open: update paihuo there" } };
  }
  return answer;
}

/** Opens a local CLI session in its agent's app, refusing non-CLI sessions. */
export function openLocal(opened: { readonly store: Store; readonly cli: Cli }, asked: string): Promise<Answer> {
  const found = sessionOf(opened.store, asked);
  if (found?.kind !== "cli") return Promise.resolve(refusal(400, "only cli sessions can open"));
  return opened.cli.open(found.sid);
}
