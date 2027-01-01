/** What a /start asks for: one task, or a batch if it has `tasks`. */

import { SIDS_MAX, WAIT_MAX_SEC } from "../core/core.ts";
import type { Answer, BatchQuestion, Caller, Core, StartQuestion } from "../core/core.ts";
import { Float, isJsonList, isJsonObject } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { isYes } from "../os/loose.ts";
import { countCharacters, strip } from "../os/text.ts";
import { givenIn, wordsIn } from "./questions.ts";
import type { Fields } from "./questions.ts";
import { WrongValue, flagIn, textOrNull, wholeNumber } from "./values.ts";

const MOST = 4;
const MOST_MAX = 16;
const SECONDS_MAX = 86_400;
const ID_MAX = 64;

const DISPATCH_PAUSED: Answer = { status: 503, body: { error: "dispatch paused", code: "dispatch_paused" } };

/** `usual` is the time of a wait, in seconds, if the batch wants one and names none. */
export async function start(core: Core, caller: Caller, fields: Fields, usual: number): Promise<Answer> {
  const paused = core.isPaused === true;
  if (fields("tasks") !== undefined) {
    const batch = batchQuestion(fields, usual);
    if (paused) return DISPATCH_PAUSED;
    return core.startBatch(caller, batch);
  }
  const { target, question } = await singleValidated(core, fields, paused);
  if (paused) return DISPATCH_PAUSED;
  // The machine that has the target checks a task: it may know more than this one.
  const task = () => ({ run: runIn(fields), fields: givenIn(fields, ["text", "report", "folder", "model", "effort"]) });
  const far = await core.startFar(caller, target, task);
  if (far !== null) return far;
  if (question === null) throw new Error("singleValidated promised a local question");
  return core.start(caller, question);
}

/** What must be right before pause or dispatch; another machine checks the task fields itself. */
async function singleValidated(core: Core, fields: Fields, paused: boolean): Promise<{ target: string; question: StartQuestion | null }> {
  const target = targetIn(fields);
  if (await core.nodeRoute(target)) {
    if (paused) nodeTaskFieldsIn(fields);
    return { target, question: null };
  }
  return { target, question: startQuestion(fields) };
}

/** What this machine checks before it tells a node the task is paused. */
function nodeTaskFieldsIn(fields: Fields): void {
  wordsIn(fields);
  runIn(fields);
}

function targetIn(fields: Fields): string {
  const target = fields("target");
  if (typeof target !== "string" || strip(target) === "") throw new WrongValue("target required");
  return strip(target);
}

export function startQuestion(fields: Fields): StartQuestion {
  const target = targetIn(fields);
  const [text, options] = [wordsIn(fields), optionsIn(fields)];
  return { target, text, ...options, model: optionIn(fields, "model"), effort: optionIn(fields, "effort") };
}

/** What a task can have over A2A too. */
export function optionsIn(fields: Fields): Pick<StartQuestion, "report" | "run" | "folder"> {
  const report = fields("report") ?? null;
  // Any other text or number is a no.
  if (report instanceof Float || isJsonList(report) || isJsonObject(report)) throw new WrongValue("report must be a boolean");
  return { report: isYes(report), run: runIn(fields), folder: optionIn(fields, "folder") };
}

function optionIn(fields: Fields, name: "folder" | "model" | "effort"): string | null {
  return textOrNull(fields(name), name);
}

function runIn(fields: Fields): string | null {
  const run = textOrNull(fields("run"), "run");
  if (run !== null && strip(run) === "") throw new WrongValue("run must be a string");
  return run && strip(run);
}

/** What is wrong with one task is wrong with the whole call: then none of them begins. */
export function batchQuestion(fields: Fields, usual: number): BatchQuestion {
  if ((fields("target") ?? null) !== null) throw new WrongValue("provide target or tasks, not both");
  const tasks = fields("tasks");
  if (!isJsonList(tasks) || tasks.length === 0) throw new WrongValue("tasks must be a non-empty list");
  if (tasks.length > SIDS_MAX) throw new WrongValue(`at most ${SIDS_MAX} tasks allowed`);
  const common = commonFields(fields);
  const { run, most, isWaiting, timeout } = common;
  const named = namedTasks(tasks).map(({ id, item }) => {
    const { limit, ...task } = ownFields(item, common);
    return { id, task, limit };
  });
  return { run, most, tasks: named, timeout: isWaiting ? (timeout ?? usual) : null };
}

/** The tasks with their names. Those without one get the first of t1, t2, ... that nobody has. */
function namedTasks(tasks: readonly JsonValue[]): { readonly id: string; readonly item: JsonObject }[] {
  const used = new Set<string>();
  const found = tasks.map((item) => {
    if (!isJsonObject(item)) throw new WrongValue("each task must be an object");
    const id = idIn(item.get("id") ?? null);
    if (id !== null && used.has(id)) throw new WrongValue(`duplicate task id: ${id}`);
    if (id !== null) used.add(id);
    return { id, item };
  });
  let number = 0;
  const free = (): string => {
    do number += 1;
    while (used.has(`t${number}`));
    return `t${number}`;
  };
  return found.map(({ id, item }) => ({ id: id ?? free(), item }));
}

/** The fields next to `tasks`: they count for all of them. */
function commonFields(fields: Fields) {
  const text = fields("text") ?? null;
  if (text !== null && (typeof text !== "string" || text === "")) throw new WrongValue("text must be a non-empty string");
  const [folder, model, effort] = [optionIn(fields, "folder"), optionIn(fields, "model"), optionIn(fields, "effort")];
  const flag = (name: string): boolean => (fields(name) ?? null) !== null && flagIn(fields(name), name);
  const [report, run] = [flag("report"), runIn(fields)];
  return {
    ...{ text, folder, model, effort, report, run },
    most: within(fields("max_concurrent"), "max_concurrent", MOST_MAX) ?? MOST,
    limit: within(fields("task_timeout"), "task_timeout", SECONDS_MAX),
    isWaiting: flag("wait"),
    timeout: wholeNumber(fields("timeout"), "timeout", 1, WAIT_MAX_SEC),
  };
}

/** Those of a task itself, or else the common ones. */
function ownFields(task: JsonObject, common: ReturnType<typeof commonFields>) {
  const own: Fields = (name) => task.get(name) ?? undefined;
  const target = own("target");
  if (typeof target !== "string" || strip(target) === "") throw new WrongValue("task target required");
  const text = own("text") ?? common.text;
  if (typeof text !== "string" || text === "") throw new WrongValue("task text required");
  const folder = optionIn(own, "folder") ?? common.folder;
  const model = optionIn(own, "model") ?? common.model;
  const effort = optionIn(own, "effort") ?? common.effort;
  const report = own("report") === undefined ? common.report : flagIn(own("report"), "report");
  const limit = within(own("timeout"), "timeout", SECONDS_MAX) ?? common.limit;
  return { target: strip(target), text, report, folder, model, effort, limit };
}

/** A number from 1 to `most`; null if it is not there. Here "" is a mistake. */
function within(value: JsonValue | undefined, name: string, most: number): number | null {
  if (value === undefined || value === null) return null;
  if (value === "") throw new WrongValue(`${name} must be an integer`);
  const number = wholeNumber(value, name, -Infinity) ?? 0;
  if (number < 1 || number > most) throw new WrongValue(`${name} must be between 1 and ${most}`);
  return number;
}

/** The name of a task in its batch, or null if nobody has given it one. */
function idIn(id: JsonValue): string | null {
  if (id === null) return null;
  if (typeof id !== "string" || strip(id) === "") throw new WrongValue("task id must be a non-empty string");
  if (countCharacters(strip(id)) > ID_MAX) throw new WrongValue("task id too long");
  return strip(id);
}
