/** Which agent gets a task or a message: how its name begins says so. */

import type { JsonObject, JsonValue } from "../os/json.ts";
import { isYes } from "../os/loose.ts";
import type { Queue } from "../os/queue.ts";
import type { A2a } from "./a2a.ts";
import type { Acp } from "./acp.ts";
import { laterAnswer, refusal, withIgnored } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { DONE } from "./cli.ts";
import type { Cli } from "./cli.ts";
import { withReport } from "./cli-words.ts";
import type { Island } from "./island.ts";
import type { NodeSessions } from "./node-sessions.ts";
import { SECOND_HOP } from "./nodes.ts";
import type { Nodes } from "./nodes.ts";
import type { Line } from "./places.ts";
import { EXPERIMENTAL_OFF, refusalFor } from "./plugins.ts";
import type { Plugins } from "./plugins.ts";
import { isMoved, sessionOf, sidProblem } from "./session.ts";
import type { Store } from "./store.ts";

const MOVED_HINT =
  "{target} is a plugin now, and it is not installed here: copy experimental/{name} of the paihuo repository " +
  "to plugins/{name} and list it in plugins.json, see https://github.com/Igloo302/paihuo/tree/main/experimental";
const MOVED_SESSION =
  "this session is from before its target became a plugin: it can be read, but does not go on. Start a new one";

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
  /** `steer`, `model` and `effort` as they came, if they are there. A node gets all of them, and Vibe Island hears of `steer`. */
  readonly more?: JsonObject;
}

export interface TaskParts {
  readonly store: Store;
  readonly nodes: Nodes;
  readonly plugins: Plugins;
  readonly acp: Acp;
  readonly cli: Cli;
  readonly a2a: A2a;
  readonly far: NodeSessions;
  readonly island: Island;
  readonly queue: Queue;
}

/**
 * Starts a task, or says why not. With `line` it is one of a batch: if its target has no free
 * place, it waits there and is not refused. An agent that stays after its turn has to offer its
 * place then (see Places), because whoever has sent a batch does not end its sessions. A kind
 * without places calls `joined` as soon as it no longer matters who comes first. `hop` says that
 * another paihuo has sent the task.
 */
export async function startTask(parts: TaskParts, question: StartQuestion, line: Line | null = null, hop = false): Promise<Answer> {
  const { nodes, plugins, acp, cli, a2a, far, island } = parts;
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
  }
  const route = await nodes.route(target);
  if (route !== null) return hop ? SECOND_HOP : far.start(route, { target, run, fields: fieldsOf(question) }, line);
  if (kind !== "" && (await plugins.find(kind)) !== undefined) return acp.start({ ...question, kind, name, text }, line);
  if (kind !== "" && isMoved(kind)) return movedTarget(plugins, target, kind);
  line?.joined(); // It has places enough.
  return island.start(parts, { ...question, text });
}

function movedTarget(plugins: Plugins, target: string, name: string): Answer {
  if (!plugins.isEnabled(name)) return refusal(400, `unknown ${name} target: ${EXPERIMENTAL_OFF}`);
  if (plugins.problem !== null) return refusalFor({ name, problem: plugins.problem });
  return refusal(400, MOVED_HINT.replaceAll("{target}", target).replaceAll("{name}", name));
}

/** What a node hears of a task of a batch. A single one goes there as it came. */
function fieldsOf({ text, report, folder, model, effort }: StartQuestion): JsonObject {
  const fields = Object.entries({ text, report, folder, model, effort });
  return new Map<string, JsonValue>(fields.filter(([, value]) => value !== null && value !== false));
}

export async function sendText({ store, acp, cli, a2a, island }: TaskParts, { sid, text, more }: SendQuestion): Promise<Answer> {
  const found = sessionOf(store, sid);
  if (found === null) return sidProblem(store, sid) ?? island.send(sid, text, isYes(more?.get("steer")));
  const [model, effort] = [more?.get("model"), more?.get("effort")];
  const options = {
    ...(typeof model === "string" ? { model } : {}),
    ...(typeof effort === "string" ? { effort } : {}),
  };
  if (found.kind === "acp") return acp.send(found.sid, text, options);
  const unused = (["model", "effort"] as const).filter((key) => options[key] !== undefined);
  const nulls = { model: options.model ?? null, effort: options.effort ?? null };
  if (found.kind === "a2a") return withIgnored(await a2a.send(found.sid, text), nulls, unused);
  if (found.kind === "cli") return withIgnored(await cli.send(found.sid, text), nulls, unused);
  return isMoved(found.kind) ? refusal(410, MOVED_SESSION) : laterAnswer(`/send for ${found.kind}: sessions`);
}

export async function stopSession(parts: TaskParts, sid: string): Promise<Answer> {
  const { store, acp, cli, a2a, island } = parts;
  const problem = sidProblem(store, sid);
  if (problem !== null) return problem;
  const found = sessionOf(store, sid);
  if (found === null) return island.tell(["stop", sid]);
  if (found.kind === "acp") return acp.stop(found.sid);
  if (found.kind === "a2a") return a2a.stop(found.sid);
  if (found.kind === "cli") return cli.stop(found.sid);
  return isMoved(found.kind) ? settleMoved(parts, found.sid) : laterAnswer(`/stop for ${found.kind}: sessions`);
}

async function settleMoved({ store, queue }: TaskParts, sid: string): Promise<Answer> {
  await queue.run(sid, async () => {
    const entry = store.get(sid);
    if (entry === undefined) return;
    const ended = entry.get("activity") === "failed" ? {} : { activity: "done" };
    await store.record(sid, "stop", { expired: true, ...ended });
  });
  return { status: 200, body: DONE };
}
