/**
 * What the paihuo on another machine has answered, or why there is no answer.
 *
 * It may be of another version, broken or hostile, so what cannot be used is an error of ours that
 * names the node. It may also repeat its key, and nobody here may see that.
 */

import type { Answer as HttpAnswer } from "../os/http-client.ts";
import { JsonError, isJsonList, isJsonObject, parseJson } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { textOf } from "../os/loose.ts";
import { firstCharacters, oneLine, strictText } from "../os/text.ts";
import { isId, objectsIn } from "./a2a-words.ts";
import { WORDS_MAX } from "./answer.ts";
import type { Answer } from "./answer.ts";
import { fitted } from "./fitted.ts";
import type { Entry } from "./frozen.ts";
import type { Node } from "./nodes.ts";
import { RemoteError, tokenCleaner } from "./remote.ts";
import { isOnNode } from "./session.ts";

/** In one answer. A list of sessions of 5 MB has fewer. */
export const VALUES_MAX = 500_000;
/** Of the lists and objects in an answer. */
const DEPTH_MAX = 100;
/** Characters of a reason in the lists. */
const REASON_MAX = 300;
/** Two errors of ours that say that the node has done nothing. */
const UNREACHABLE = "node unreachable";
export const WRONG_KEY = "node refused the key";
const ESCAPED = /\\(?:u([0-9A-Fa-f]{4})|(["\\/]))/g;
const TIERS: readonly (JsonValue | undefined)[] = ["standard", "experimental"];
const EXPERIMENTAL = /^(?:grokbot|gemini|doubao):/;

/** What has come of a question to a node. */
export interface Told {
  readonly status: number;
  readonly said: JsonObject;
  /** Whether the node itself has said that. If not, it is what we have to say about it. */
  readonly isFromNode: boolean;
  /** Whether another try may help in a moment. */
  readonly again: boolean;
}

/** For a node that gave no answer that can be passed on. */
export function failed(node: Node, status: number, error: string, reason: string, again: boolean): Told {
  const words = reason === "" ? [] : [["stderr", firstCharacters(reason, WORDS_MAX)] as const];
  return { status, said: new Map([["error", error], ["node", node.name], ...words]), isFromNode: false, again };
}

/** The same in words. `notSure` is for whoever reads it after the question has gone out, which `isOut` tells. */
export function noAnswer(node: Node, error: RemoteError, isOut: boolean, notSure: string, token: string | null): Told {
  const { how, again } = error;
  const reason = tokenCleaner(token)(error.message);
  if (!isOut || how === "refused") return failed(node, 502, UNREACHABLE, reason, again);
  const words = [reason.replace("no answer: ", ""), notSure].filter(Boolean).join("; ");
  const isNone = how === "lost" || how === "late" || how === "stopped";
  return isNone ? failed(node, 504, "no answer from node", words, again) : failed(node, 502, "invalid answer from node", words, again);
}

/** An error in one line. */
export function wordsOf({ said }: Told): string {
  const words = ["error", "stderr"].map((name) => textOf(said.get(name))).filter(Boolean);
  return firstCharacters(oneLine(words.join(": ")), REASON_MAX);
}

/** Whether the node has surely done nothing with what was sent to it. */
export function isRefused({ status, said, isFromNode }: Told): boolean {
  if (isFromNode) return status >= 400 && status < 500;
  return [UNREACHABLE, WRONG_KEY].some((error) => said.get("error") === error);
}

/** The JSON object in an answer, without the key. RemoteError if there is none, or if no paihuo would say that. */
export function answerIn({ status, body }: HttpAnswer, token: string | null): JsonObject {
  if (status >= 300 && status < 400) throw new RemoteError(`a redirect is not followed (HTTP ${status})`);
  if (status !== 200 && !(status >= 400 && status < 600)) throw new RemoteError(`not a status of paihuo (HTTP ${status})`);
  // Millions of tiny values would keep all other requests waiting.
  if (commasIn(body) > VALUES_MAX) throw new RemoteError(`more than ${VALUES_MAX} values`);
  const found = strictJson(strictText(body));
  // A proxy such as Tailscale Serve says 502 while paihuo restarts there.
  if (!isJsonObject(found)) throw new RemoteError(`not a JSON object (HTTP ${status})`, { again: status >= 500 });
  return withTexts(found, keyCleaner(token)) as JsonObject;
}

/** Also those that are written as "\u002c". */
function commasIn(body: Buffer): number {
  let count = 0;
  for (const byte of body) if (byte === 0x2c) count += 1;
  for (let at = body.indexOf("\\u002"); at >= 0; at = body.indexOf("\\u002", at + 5)) count += 1;
  return count;
}

/** Null if it is no JSON, or if other programs may fail to read it. */
function strictJson(text: JsonValue | undefined): JsonValue {
  if (typeof text !== "string") return null;
  try {
    return parseJson(text, DEPTH_MAX);
  } catch (error) {
    if (error instanceof JsonError) return null;
    throw error;
  }
}

/** Takes a key out of a text. That may be JSON, and whoever reads it sees what is escaped there. */
function keyCleaner(token: string | null): (text: string) => string {
  const clean = tokenCleaner(token);
  return (text) => {
    const found = clean(text);
    if (token === null || !found.includes("\\")) return found;
    const plain = found.replace(ESCAPED, (_, hex: string | undefined, char = "") => (hex === undefined ? char : String.fromCharCode(Number.parseInt(hex, 16))));
    return plain.includes(token) ? plain.replaceAll(token, "[token]") : found;
  };
}

/** A copy of a value, with all texts and names in it changed. */
function withTexts(value: JsonValue, change: (text: string) => string): JsonValue {
  if (typeof value === "string") return change(value);
  if (isJsonList(value)) return value.map((item) => withTexts(item, change));
  if (!isJsonObject(value)) return value;
  return new Map([...value].map(([name, item]) => [change(name), withTexts(item, change)]));
}

/** The answer of a node as this paihuo gives it: a sid has the name of the node in front. */
export function passOn(node: Node, { status, said }: Told): Answer {
  const page = strictJson(said.get("stdout"));
  const stdout = isJsonObject(page) && page.has("sid") ? { stdout: fitted(namedHere(node, page)) } : {};
  const body = Object.fromEntries(namedHere(node, said));
  return { status, body: { ...body, ...stdout, ...(status >= 200 && status < 300 ? {} : { node: node.name }) } };
}

function namedHere(node: Node, said: JsonObject): JsonObject {
  const sid = said.get("sid");
  return typeof sid === "string" && sid !== "" ? new Map([...said, ["sid", `${node.name}/${sid}`]]) : said;
}

export type ListKind = "targets" | "sessions";
export interface Listed {
  readonly rows: readonly JsonObject[];
  /** "ok", or why there are none. */
  readonly state: string;
}

/** The rows in a list of a node, with the names that this machine uses. `entryOf` gives what we have of a session. */
export function rowsIn(node: Node, kind: ListKind, told: Told, entryOf: (sid: string) => Entry | undefined): Listed {
  const { status, said, isFromNode } = told;
  if (!isFromNode) return { rows: [], state: wordsOf(told) };
  if (status !== 200) return { rows: [], state: firstCharacters(`${oneLine(textOf(said.get("error"))) || "error"} (HTTP ${status})`, REASON_MAX) };
  const all = strictJson(said.get("stdout"));
  const items = isJsonObject(all) ? all.get(kind) : null;
  if (!isJsonList(items)) return { rows: [], state: `invalid answer from node: no list of ${kind}` };
  const rows = objectsIn(items).flatMap((row) => (kind === "targets" ? targetRow(node, row) : sessionRow(node, row, entryOf)));
  return { rows, state: "ok" };
}

function targetRow({ name }: Node, row: JsonObject): JsonObject[] {
  const id = row.get("id");
  if (!isId(id)) return [];
  const tier = TIERS.includes(row.get("tier")) ? [] : [["tier", EXPERIMENTAL.test(id) ? "experimental" : "standard"] as const];
  return [new Map<string, JsonValue>([...row, ["node", name], ["id", `${name}/${id}`], ...tier])];
}

function sessionRow({ name }: Node, row: JsonObject, entryOf: (sid: string) => Entry | undefined): JsonObject[] {
  const id = row.get("sid");
  if (!isId(id)) return [];
  const sid = `${name}/${id}`;
  const entry = entryOf(sid);
  const isMine = isOnNode(entry);
  return [new Map<string, JsonValue>([...row, ["node", name], ["sid", sid], ["mine", isMine], ["run", isMine ? (entry?.get("run") ?? null) : null]])];
}
