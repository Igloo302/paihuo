/** Which agent gets a task or a message: how its name begins says so. */

import type { Queue } from "../os/queue.ts";
import type { A2a } from "./a2a.ts";
import type { Acp } from "./acp.ts";
import { laterAnswer, refusal, withIgnored } from "./answer.ts";
import type { Answer } from "./answer.ts";
import type { Cli } from "./cli.ts";
import { withReport } from "./cli-words.ts";
import type { Island } from "./island.ts";
import type { Line } from "./places.ts";
import type { Plugins } from "./plugins.ts";
import { sessionOf, sidProblem } from "./session.ts";
import type { Store } from "./store.ts";
import type { Targets } from "./targets.ts";

/** One task. No field is an empty text; null stands for what nobody has named. */
export interface StartQuestion {
  /** As in the list of targets, without spaces around it. */
  readonly target: string;
  readonly text: string;
  /** Whether the agent is asked for a line with its conclusion. */
  readonly report: boolean;
  /** A label for wait(). */
  readonly run: string | null;
  readonly folder: string | null;
  readonly model: string | null;
  readonly effort: string | null;
}

/** The next message in a session. */
export interface SendQuestion {
  readonly sid: string;
  readonly text: string;
  /** Only for Vibe Island: whether it is for the turn that runs just now. By default it is not. */
  readonly steer?: boolean;
}

export interface TaskParts {
  readonly store: Store;
  readonly targets: Targets;
  readonly plugins: Plugins;
  readonly acp: Acp;
  readonly cli: Cli;
  readonly a2a: A2a;
  readonly island: Island;
  readonly queue: Queue;
}

/**
 * Starts a task, or says why not. With `line` it is one of a batch: if its target has no free
 * place, it waits there and is not refused. An agent that stays after its turn has to offer its
 * place then (see Places), because whoever has sent a batch does not end its sessions. A kind
 * without places calls `joined` as soon as it no longer matters who comes first.
 */
export async function startTask(parts: TaskParts, question: StartQuestion, line: Line | null = null): Promise<Answer> {
  const { targets, plugins, acp, cli, a2a, island } = parts;
  const { target, run, folder } = question;
  const text = question.report ? withReport(question.text) : question.text;
  const colon = Math.max(0, target.indexOf(":"));
  const [kind, name] = [target.slice(0, colon), target.slice(colon + 1)];
  switch (kind) {
    case "acp":
      return acp.start({ ...question, kind, name, text }, line);
    case "cli":
      return withIgnored(await cli.start({ name, text, run, folder }, line), question, ["model", "effort"]);
    case "a2a": // The other side has its own folder, and nobody is told of ours.
      return withIgnored(await a2a.start({ name, text, run }, line), question, ["folder", "model", "effort"]);
    case "grokbot":
    case "gemini":
    case "doubao":
      return refusal(400, `unknown ${kind} target`);
  }
  const [node = ""] = target.split("/", 1);
  if (node !== target && (await targets.hasNode(node))) return laterAnswer("/start on another machine");
  if (kind !== "" && (await plugins.find(kind)) !== undefined) return acp.start({ ...question, kind, name, text }, line);
  line?.joined(); // It has places enough.
  return island.start(parts, { ...question, text });
}

export async function sendText({ store, acp, cli, a2a, island }: TaskParts, { sid, text, steer = false }: SendQuestion): Promise<Answer> {
  const found = sessionOf(store, sid);
  if (found === null) return sidProblem(store, sid) ?? island.tell(["send", sid, text, ...(steer ? ["--steer"] : [])]);
  if (found.kind === "acp") return acp.send(found.sid, text);
  if (found.kind === "a2a") return a2a.send(found.sid, text);
  return found.kind === "cli" ? cli.send(found.sid, text) : laterAnswer(`/send for ${found.kind}: sessions`);
}

export async function stopSession({ store, acp, cli, a2a, island }: TaskParts, sid: string): Promise<Answer> {
  const problem = sidProblem(store, sid);
  if (problem !== null) return problem;
  const found = sessionOf(store, sid);
  if (found === null) return island.tell(["stop", sid]);
  if (found.kind === "acp") return acp.stop(found.sid);
  if (found.kind === "a2a") return a2a.stop(found.sid);
  return found.kind === "cli" ? cli.stop(found.sid) : laterAnswer(`/stop for ${found.kind}: sessions`);
}
