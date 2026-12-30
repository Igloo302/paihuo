/** What the command of Vibe Island is asked, and what its words mean. Nothing here starts or reads anything. */

import { isJsonList, isJsonObject, pythonJsonIn, pythonStr } from "../os/json.ts";
import type { JsonObject, JsonValue, Writable } from "../os/json.ts";
import { countCharacters, firstCharacters, resultOf, strip } from "../os/text.ts";
import { frozen } from "./frozen.ts";
import type { Row } from "./session.ts";
import type { StartQuestion } from "./tasks.ts";

/** The app, and not its command, which may be a link into it. */
const APP = /\/Vibe Island\.app\/Contents\/MacOS\/(?!island *$)[^/\n]+$/m;
const EARLIER = 20;
const EARLIER_MAX = 50;
const FIND_SEC = 30;
const FIND_MAX_SEC = 600;
/** So long the command may take in any case, and so much longer than its own time limit. */
const LEAST_SEC = 60;
const MORE_SEC = 5;
const PREVIEW_MAX = 80;
const SHORT_SID = 6;

/** What only its command can tell. Null stands for the usual number, and Infinity is one, too. */
export type IslandQuestion =
  | { readonly what: "usage" }
  | { readonly what: "earlier"; readonly limit: number | null }
  | { readonly what: "find"; readonly q: string; readonly timeout: number | null }
  | { readonly what: "tasks"; readonly pending: boolean }
  /** The digits as somebody has written them: paihuo has no maximum of its own here. */
  | { readonly what: "inbox"; readonly limit: string | null };

/** The words for its command, and the seconds that it may take. */
export function wordsFor(question: IslandQuestion): { readonly words: readonly string[]; readonly seconds: number } {
  const { what } = question;
  switch (what) {
    case "usage":
      return { words: [what], seconds: LEAST_SEC };
    case "earlier":
      return { words: [what, "--limit", String(Math.min(question.limit ?? EARLIER, EARLIER_MAX))], seconds: LEAST_SEC };
    case "tasks":
      return { words: question.pending ? [what, "--pending"] : [what], seconds: LEAST_SEC };
    case "inbox":
      return { words: question.limit === null ? [what] : [what, "--limit", question.limit], seconds: LEAST_SEC };
    case "find": {
      const seconds = Math.min(question.timeout ?? FIND_SEC, FIND_MAX_SEC);
      return { words: [what, question.q, "--timeout", String(seconds)], seconds: Math.max(LEAST_SEC, seconds + MORE_SEC) };
    }
  }
}

/** What it gets is as somebody has written it: the folder is not looked at. */
export function startWords({ target, text, folder, model, effort }: StartQuestion): readonly string[] {
  const options = { folder, model, effort };
  return ["start", target, text, ...Object.entries(options).flatMap(([name, value]) => (value === null ? [] : [`--${name}`, value]))];
}

/** Whether these programs run without the app. If there are none, nobody knows. */
export function isAppClosed(programs: string): boolean {
  return strip(programs) !== "" && !APP.test(programs);
}

/**
 * The sid of a session that has just begun, from whatever the command says about it. Null if there
 * is none. It is a copy: as a part of a long answer it would keep all of that in memory.
 */
export function sidIn(text: string): string | null {
  const answer = pythonJsonIn(text);
  const inside = isJsonObject(answer) ? [answer, ...["session", "result", "started"].map((name) => answer.get(name))] : [];
  for (const one of inside.filter(isJsonObject)) {
    const sid = ["sid", "sessionId", "id"].map((name) => one.get(name)).find((value) => typeof value === "string" && strip(value) !== "");
    if (typeof sid === "string") return strip(sid).toWellFormed();
  }
  const found = /"sid"\s*:\s*"([^"]+)"/.exec(text)?.[1];
  return found === undefined ? null : String(frozen(found));
}

/** The conclusion in an answer to `show`: null without one, undefined if nobody can read it. */
export function resultIn(text: string): string | null | undefined {
  const answer = pythonJsonIn(text);
  if (!isJsonObject(answer)) return undefined;
  const items = answer.get("items");
  const texts = (isJsonList(items) ? items : []).filter(isJsonObject).flatMap((item) => [item.get("text"), item.get("summary")]);
  const results = [...texts, answer.get("markdown")].map((words) => (typeof words === "string" ? resultOf(words) : null));
  return results.findLast((result) => result !== null) ?? null;
}

/** The rows in an answer to `sessions`, as they are. Null if it is something else. */
export function sessionsIn(answer: JsonValue | undefined): readonly JsonValue[] | null {
  const rows = isJsonObject(answer) ? answer.get("sessions") : answer;
  return isJsonList(rows) ? rows : null;
}

/** The row with this sid, or the only one that begins with it. */
export function rowWith(rows: readonly JsonValue[], sid: string): JsonObject | null {
  const known = new Map(rows.filter(isJsonObject).map((row) => [row.get("sid"), row]));
  const row = known.get(sid);
  if (row !== undefined || countCharacters(sid) < SHORT_SID) return row ?? null;
  const [found, ...others] = [...known].filter(([other]) => typeof other === "string" && other.startsWith(sid));
  return found === undefined || others.length > 0 ? null : found[1];
}

/** What a list of Vibe Island has for ours. */
export interface Listed {
  readonly rows: readonly Row[];
  /** What else belongs into the answer, before our rows and after them. */
  readonly before: { readonly [name: string]: Writable };
  readonly after: { readonly [name: string]: Writable };
}

/** One of its lists: how to ask for it, and what its answer means. */
export interface ListQuestion {
  readonly words: readonly string[];
  /** For when there is no answer. */
  readonly none: Listed;
  /** Null if the text is no such list. */
  readonly read: (text: string) => Listed | null;
}

export const TARGETS: ListQuestion = { words: ["start", "--list"], none: { rows: [], before: { folders: [] }, after: {} }, read: targetRows };

/** `begun` gives the sessions that paihuo has begun, with their targets. It is asked when there is an answer. */
export function sessionsQuestion(begun: () => ReadonlyMap<string, JsonValue>): ListQuestion {
  return { words: ["sessions"], none: { rows: [], before: {}, after: {} }, read: (text) => sessionRows(text, begun()) };
}

/** Its sessions as rows of ours. */
function sessionRows(text: string, begun: ReadonlyMap<string, JsonValue>): Listed | null {
  const answer = pythonJsonIn(text);
  const rows = sessionsIn(answer);
  if (rows === null || !rows.every(isSessionRow)) return null;
  const ours = rows.map((row): Row => {
    const [sid, agent, preview] = [row.get("sid") ?? null, row.get("agent"), row.get("preview")];
    const target = typeof sid === "string" && sid !== "" ? begun.get(sid) : undefined;
    const said = isJsonObject(preview) ? (preview.get("user") ?? "") : typeof preview === "string" ? preview : "";
    const name = isJsonObject(agent) ? agent.get("name") : agent;
    return {
      sid,
      agent: typeof name === "string" ? name : "",
      activity: row.get("activity") ?? null,
      attention: row.get("attention") ?? null,
      project: row.get("project") ?? null,
      preview: { user: firstCharacters(pythonStr(said), PREVIEW_MAX) },
      createdAt: row.get("createdAt") ?? null,
      mine: target !== undefined,
      kind: "island",
      target: target ?? null,
      ...{ result: null, duration_sec: null, process_exit_code: null },
    };
  });
  return { rows: ours, before: {}, after: versionIn(answer) };
}

function isSessionRow(row: JsonValue): row is JsonObject {
  return isJsonObject(row) && !isJsonObject(row.get("sid")) && !isJsonList(row.get("sid"));
}

/** Its targets as rows of ours, without what it says about folders of the user. */
export function targetRows(text: string): Listed | null {
  const answer = pythonJsonIn(text);
  const rows = isJsonObject(answer) ? answer.get("targets") : undefined;
  if (!isJsonObject(answer) || !isJsonList(rows) || !rows.every(isJsonObject)) return null;
  const folders = answer.get("folders");
  const known = (isJsonList(folders) ? folders : []).filter(isJsonObject).map((folder) => only(folder, ["id", "name", "hint"]));
  const ours = rows.map((row): Row => {
    const plain = Object.fromEntries(["id", "label", "agent", "agentKey", "folder"].map((name) => [name, row.get(name) ?? null]));
    return { ...plain, tier: "standard", models: choicesOf(row, "models", "model"), efforts: choicesOf(row, "efforts", "effort") };
  });
  return { rows: ours, before: { folders: known.filter(({ size }) => size > 0) }, after: versionIn(answer) };
}

/** The models or efforts that a target can have. Undefined if it does not say so in one of the two ways. */
function choicesOf(row: JsonObject, name: "models" | "efforts", control: "model" | "effort"): readonly JsonObject[] | undefined {
  const [models, controls] = [row.get("models"), row.get("controls")];
  const one = isJsonObject(controls) ? controls.get(control) : undefined;
  const found = isJsonObject(models) && models.has(name) ? models.get(name) : isJsonObject(one) ? one.get("choices") : undefined;
  if (found === undefined) return undefined;
  return (isJsonList(found) ? found : []).filter(isJsonObject).map((choice) => only(choice, ["id", "label"])).filter(({ size }) => size > 0);
}

function only(object: JsonObject, names: readonly string[]): JsonObject {
  return new Map(names.flatMap((name) => (object.has(name) ? [[name, object.get(name) ?? null] as const] : [])));
}

/** It says which form its answers have. */
function versionIn(answer: JsonValue | undefined): { readonly [name: string]: Writable } {
  return isJsonObject(answer) && answer.has("v") ? { v: answer.get("v") ?? null } : {};
}
