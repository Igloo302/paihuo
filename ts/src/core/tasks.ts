/** Which agent gets a task or a message: how its name begins says so. */

import type { Queue } from "../os/queue.ts";
import { laterAnswer, refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";
import type { Cli } from "./cli.ts";
import { withReport } from "./cli-words.ts";
import type { Island } from "./island.ts";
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

export interface TaskParts {
  readonly store: Store;
  readonly targets: Targets;
  readonly cli: Cli;
  readonly island: Island;
  readonly queue: Queue;
}

export async function startTask({ targets, cli, island }: TaskParts, question: StartQuestion): Promise<Answer> {
  const { target, run, folder } = question;
  const text = question.report ? withReport(question.text) : question.text;
  const colon = Math.max(0, target.indexOf(":"));
  const [kind, name] = [target.slice(0, colon), target.slice(colon + 1)];
  switch (kind) {
    case "cli":
      return withIgnored(await cli.start({ name, text, run, folder }), question, ["model", "effort"]);
    case "acp":
    case "a2a": {
      const isThere = (await targets[kind]()).some((one) => one.name === name);
      return isThere ? laterAnswer(`/start for ${kind}: targets`) : refusal(400, `unknown ${kind} target`);
    }
    case "grokbot":
    case "gemini":
    case "doubao":
      return refusal(400, `unknown ${kind} target`);
  }
  const [node = ""] = target.split("/", 1);
  if (node !== target && (await targets.isNamed("nodes", node))) return laterAnswer("/start on another machine");
  if (kind !== "" && (await targets.isNamed("plugins", kind))) return laterAnswer("/start for plugins");
  return island.act("/start");
}

/** Tells which options the target does not use, if it has the task. */
function withIgnored(answer: Answer, question: StartQuestion, unused: readonly ("model" | "effort")[]): Answer {
  const ignored = unused.filter((name) => question[name] !== null);
  if (ignored.length === 0 || !("sid" in answer.body)) return answer;
  return { status: answer.status, body: { ...answer.body, ignored } };
}

export async function sendText({ store, cli, island }: TaskParts, sid: string, text: string): Promise<Answer> {
  const found = sessionOf(store, sid);
  if (found === null) return sidProblem(store, sid) ?? island.act("/send");
  return found.kind === "cli" ? cli.send(found.sid, text) : laterAnswer(`/send for ${found.kind}: sessions`);
}

export async function stopSession({ store, cli, island }: TaskParts, sid: string): Promise<Answer> {
  const problem = sidProblem(store, sid);
  if (problem !== null) return problem;
  const found = sessionOf(store, sid);
  if (found === null) return island.act("/stop");
  return found.kind === "cli" ? cli.stop(found.sid) : laterAnswer(`/stop for ${found.kind}: sessions`);
}
