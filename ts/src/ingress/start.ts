/** What a /start asks for: one task, or a batch if it has `tasks`. */

import { SIDS_MAX, WAIT_MAX_SEC, laterAnswer } from "../core/core.ts";
import type { Answer, BatchQuestion, Caller, Core, StartQuestion } from "../core/core.ts";
import { Float, isJsonList, isJsonObject } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { countCharacters, strip } from "../os/text.ts";
import { wordsIn } from "./questions.ts";
import type { Fields } from "./questions.ts";
import { WrongValue, flagIn, isYes, textOrNull, wholeNumber } from "./values.ts";

const MOST = 4;
const MOST_MAX = 16;
const SECONDS_MAX = 86_400;
const ID_MAX = 64;

/** `usual` is the time of a wait, in seconds, if the batch wants one and names none. */
export async function start(core: Core, caller: Caller, fields: Fields, usual: number): Promise<Answer> {
  if (fields("tasks") === undefined) return core.start(caller, startQuestion(fields));
  const question = batchQuestion(fields, usual);
  return typeof question === "string" ? laterAnswer(`/start with ${question}`) : core.startBatch(caller, question);
}

export function startQuestion(fields: Fields): StartQuestion {
  const target = fields("target");
  if (typeof target !== "string" || strip(target) === "") throw new WrongValue("target required");
  const [text, report] = [wordsIn(fields), fields("report") ?? null];
  // Any other text or number is a no.
  if (report instanceof Float || isJsonList(report) || isJsonObject(report)) throw new WrongValue("report must be a boolean");
  const run = runIn(fields);
  const [folder, model, effort] = [optionIn(fields, "folder"), optionIn(fields, "model"), optionIn(fields, "effort")];
  return { target: strip(target), text, report: isYes(report), run, folder, model, effort };
}

function optionIn(fields: Fields, name: "folder" | "model" | "effort"): string | null {
  return textOrNull(fields(name), name);
}

function runIn(fields: Fields): string | null {
  const run = textOrNull(fields("run"), "run");
  if (run !== null && strip(run) === "") throw new WrongValue("run must be a string");
  return run && strip(run);
}

/** A batch with one task. For one that nobody can run yet, it is what comes later. */
export function batchQuestion(fields: Fields, usual: number): BatchQuestion | string {
  if ((fields("target") ?? null) !== null) throw new WrongValue("provide target or tasks, not both");
  const tasks = fields("tasks");
  if (!isJsonList(tasks) || tasks.length === 0) throw new WrongValue("tasks must be a non-empty list");
  if (tasks.length > SIDS_MAX) throw new WrongValue(`at most ${SIDS_MAX} tasks allowed`);
  const [task, ...others] = tasks;
  if (others.length > 0) return "more than one task";
  const common = commonFields(fields);
  if (!isJsonObject(task)) throw new WrongValue("each task must be an object");
  const id = idIn(task.get("id") ?? null);
  const { limit, ...own } = ownFields(task, common);
  if (limit !== null) return "a timeout for a task";
  return { id, task: { ...own, run: common.run }, timeout: common.isWaiting ? (common.timeout ?? usual) : null, most: common.most };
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

/** The name of the only task in its batch. */
function idIn(id: JsonValue): string {
  if (id === null) return "t1";
  if (typeof id !== "string" || strip(id) === "") throw new WrongValue("task id must be a non-empty string");
  if (countCharacters(strip(id)) > ID_MAX) throw new WrongValue("task id too long");
  return strip(id);
}
