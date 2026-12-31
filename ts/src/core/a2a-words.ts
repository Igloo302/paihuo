/**
 * What the card and the answers of an A2A agent mean.
 *
 * Nothing here asks anybody. An agent may be written by anyone: any field may be missing or of
 * another type, and then it means what it means in paihuo.py.
 */

import { LOG_MAX } from "../os/files.ts";
import { isJsonList, isJsonObject, isTruthy, pythonStr, writeJson } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { countCharacters, firstCharacters, hasLines, lastLine, oneLine, resultOf, strip, stripEnd } from "../os/text.ts";
import { partsOf, pathFrom } from "../os/url.ts";
import { A2A_STATES, isA2aVersion } from "./a2a-protocol.ts";
import type { A2aState } from "./a2a-protocol.ts";
import { RemoteError } from "./remote.ts";
import { orElse } from "./session.ts";

/** Characters of an id that we keep, and of what registry.json has of a card. */
export const ID_MAX = 1000;
export const FIELD_MAX = 4000;
const REASON_MAX = 300;
const CARDS = ["/.well-known/agent-card.json", "/.well-known/agent.json"];
const BAD_CARD = "invalid Agent Card";
/** How the reason begins if a task did not succeed. */
const FAILS: Readonly<Partial<Record<A2aState, string>>> = {
  rejected: "rejected",
  auth_required: "auth required",
  canceled: "canceled by the remote agent",
};

/** How to talk to an agent, as its card says. */
export interface Interface {
  /** With its query. */
  readonly path: string;
  /** Two numbers, such as "1.0". */
  readonly version: string;
  /** "" if it has none. */
  readonly tenant: string;
}

/** Where the card of a target may be: what to ask for, and the address that this is. `shown` is for people. */
export function cardPlaces(target: string): { readonly cards: readonly { readonly path: string; readonly url: string }[]; readonly shown: string } {
  const { scheme, place, path, query } = partsOf(target) ?? { scheme: "", place: "", path: "", query: "" };
  const start = `${scheme}://${place}`;
  const names = path.endsWith(".json") ? [path] : CARDS.map((end) => stripEnd(path, "/") + end);
  const paths = names.map((name) => name + (query ? `?${query}` : ""));
  return { cards: paths.map((name) => ({ path: name, url: start + name })), shown: start + path };
}

interface Offer extends Pick<Interface, "version"> {
  readonly binding: JsonValue;
  readonly item: JsonObject;
}

/**
 * Of the address of an interface only the path counts: a card must not send the token to another
 * machine, and many cards name an address that only the machine of the agent knows. `cardUrl` is
 * that of the card. RemoteError if we can use none of them.
 */
export function chooseInterface(card: JsonObject, cardUrl: string): Interface {
  const offers = offersOf(card).filter(({ item }) => typeof item.get("url") === "string");
  const usable = offers.filter(({ binding, version }) => binding === "JSONRPC" && isA2aVersion(version));
  // 1.0, then another 1.x, then 0.3; the first one if there are several.
  const best = usable.find(({ version }) => version === "1.0") ?? usable.find(({ version }) => version !== "0.3") ?? usable[0];
  if (best === undefined) {
    const names = new Set(offers.map(({ binding, version }) => `${pythonStr(binding)} ${version}`));
    throw new RemoteError(`no JSON-RPC interface of version 1 or 0.3 (offered: ${oneLine([...names].join(", ")) || "none"})`);
  }
  const { version, item } = best;
  const [path, tenant] = [pathFrom(cardUrl, textIn(item, "url")), textIn(item, "tenant")];
  if (path === null) throw new RemoteError(`${BAD_CARD}: bad url`);
  const chosen = { path, version, tenant };
  for (const [name, value] of Object.entries(chosen)) {
    if (countCharacters(value) > FIELD_MAX) throw new RemoteError(`${BAD_CARD}: the ${name} is too long`);
  }
  return chosen;
}

/** All interfaces. A card of 0.3 has them in other fields, and one card may have both. */
function offersOf(card: JsonObject): Offer[] {
  const old = (item: JsonObject): Offer => ({ binding: item.get("transport") ?? null, version: "0.3", item });
  const own = { binding: orElse(card.get("preferredTransport"), "JSONRPC"), version: "0.3", item: card };
  const offers = objectsIn(card.get("supportedInterfaces")).map((item) => {
    // Only the first two numbers count: "0.3.0" is 0.3.
    const version = pythonStr(orElse(item.get("protocolVersion"), "1.0")).split(".").slice(0, 2).join(".");
    return { binding: item.get("protocolBinding") ?? null, version, item };
  });
  return [own, ...objectsIn(card.get("additionalInterfaces")).map(old), ...offers];
}

/** The task or the message in a result, in the format of 1.0 or 0.3. RemoteError if there is none. */
export function answerIn(result: JsonValue): JsonObject {
  const all = isJsonObject(result) ? result : new Map<string, JsonValue>();
  const answer = [all.get("task"), all.get("message")].find(isTruthy) ?? all;
  if (isJsonObject(answer) && (isTask(answer) || isJsonList(answer.get("parts")))) return answer;
  throw new RemoteError("invalid answer: neither a task nor a message");
}

export function isId(value: JsonValue | undefined): value is string {
  return typeof value === "string" && value !== "" && countCharacters(value) <= ID_MAX;
}

/** Without a status it has not begun yet; some servers answer so. */
export function isTask(answer: JsonObject): boolean {
  const status = answer.get("status");
  return isId(answer.get("id")) && (!isTruthy(status) || isJsonObject(status));
}

/** A state that nobody knows means that it is running, and a message is the end. */
export function stateIn(answer: JsonObject): A2aState {
  if (!isTask(answer)) return "completed";
  const status = answer.get("status");
  const said = pythonStr((isJsonObject(status) ? status.get("state") : null) ?? null);
  const name = said.toLowerCase().replaceAll("-", "_").replaceAll("task_state_", "");
  return A2A_STATES.find((state) => state === name) ?? "working";
}

export interface Words {
  /** What the agent says about the state of the task. */
  readonly note: string;
  /** What it has made. */
  readonly output: string;
  /** All that there is to show. */
  readonly text: string;
}

export function wordsOf(answer: JsonObject, state: A2aState): Words {
  if (!isTask(answer)) return { note: "", output: "", text: partsText(answer) };
  const status = answer.get("status");
  const note = partsText(isJsonObject(status) ? status.get("message") : null);
  const lines = new DataLines();
  const output = joined("\n\n", objectsIn(answer.get("artifacts")).map((artifact) => partsText(artifact, lines)));
  return { note, output, text: shownText(state, note, output) || historyText(answer) };
}

function shownText(state: A2aState, note: string, output: string): string {
  if (state === "submitted" || state === "working") return output || note;
  if (state !== "completed") return joined("\n\n", [note, output]);
  return holdsLines(output, note) ? output : joined("\n\n", [output, note]); // Some agents say it in both places.
}

/** Whether these lines are in a text, next to each other. */
export function holdsLines(text: string, lines: string): boolean {
  return hasLines(strip(text), strip(lines));
}

/** What the agent said last, unless the user has spoken since. */
function historyText(task: JsonObject): string {
  for (const message of objectsIn(task.get("history")).toReversed()) {
    const role = message.get("role");
    if (role !== "ROLE_AGENT" && role !== "agent") break;
    const text = partsText(message);
    if (text !== "") return text;
  }
  return "";
}

/** The text of a message or an artifact; "" if it says nothing. `lines` is for all that becomes one text. */
function partsText(holder: JsonValue | undefined, lines = new DataLines()): string {
  const texts: string[] = [];
  let pieces: string[] = [];
  for (const part of objectsIn(isJsonObject(holder) ? holder.get("parts") : null)) {
    const text = part.get("text");
    if (typeof text === "string") pieces.push(text);
    else {
      texts.push(joinedPieces(pieces), otherPart(part, lines));
      pieces = [];
    }
  }
  const text = joined("\n", [...texts, joinedPieces(pieces)]);
  return strip(text) === "" ? "" : text;
}

/**
 * The text of parts that are next to each other. An agent that streams its answer leaves a part
 * for every piece of it. White space where two of them meet gives that away; other parts get lines
 * of their own, and a conclusion always does.
 */
function joinedPieces(all: readonly string[]): string {
  const pieces = all.filter((piece) => piece !== "");
  const isBlank = (char: string | undefined): boolean => strip(char ?? "x") === "";
  const isStreamed = pieces.some((piece, at) => at > 0 && (isBlank(pieces[at - 1]?.at(-1)) || isBlank(piece[0])));
  const needsLine = (piece: string, before = "\n"): boolean => (!isStreamed || piece.startsWith("RESULT:")) && !before.endsWith("\n");
  // Not one text that grows: a look at its end takes the longer, the more there is.
  return pieces.map((piece, at) => (needsLine(piece, pieces[at - 1]) ? `\n${piece}` : piece)).join("");
}

/**
 * Writes data like writeJson(data, 2), but leaves out what comes after more spaces than a log has
 * room for. In data of a thousand levels each small number has a line of 2,000 characters: an answer
 * of 3 MB would take more memory than there is, and paihuo would end with all that runs in it.
 */
class DataLines {
  #spaces = 0;

  textOf(data: JsonValue): string {
    const pieces: string[] = [];
    this.#write(data, "\n", pieces);
    return pieces.join("");
  }

  #write(value: JsonValue, line: string, pieces: string[]): void {
    if (!isJsonList(value) && !isJsonObject(value)) return void pieces.push(writeJson(value));
    const [open, close] = isJsonList(value) ? "[]" : "{}";
    const inner = `${line}  `;
    let before = open;
    for (const [name, item] of value.entries()) {
      if (this.#spaces > LOG_MAX) break;
      this.#spaces += inner.length;
      pieces.push(typeof name === "string" ? `${before}${inner}${writeJson(name)}: ` : before + inner);
      this.#write(item, inner, pieces);
      before = ",";
    }
    pieces.push(before === open ? `${open}${close}` : line + close);
  }
}

/** What stands for a part that is not text. */
function otherPart(part: JsonObject, lines: DataLines): string {
  const data = part.get("data") ?? null;
  if (data !== null) return lines.textOf(data);
  const file = part.get("file");
  const held = isJsonObject(file) ? file : part;
  if (!["raw", "url", "bytes", "uri"].some((name) => isTruthy(held.get(name)))) return "";
  const either = (name: string, other: string): string => oneLine(pythonStr(orElse(held.get(name), orElse(held.get(other), ""))));
  const label = joined(" ", ["file", either("filename", "name")]);
  return `[${joined(", ", [label, either("mediaType", "mimeType"), "not downloaded"])}]`;
}

/** The conclusion of a task that did not succeed. */
export function failureOf(state: A2aState, note: string, output: string): string {
  const said = state === "failed" && note === "" ? (lastLine(output) ?? "the remote agent gave no reason") : note;
  const result = resultOf(said) ?? "";
  // The first paragraph is enough.
  const reason = oneLine(result.startsWith("FAIL") ? result : strip(said).split("\n\n", 1)[0]);
  return failLine(joined(": ", [FAILS[state] ?? "", reason.replace(/^FAIL(?![\p{L}\p{N}_])[ :]*/u, "")]));
}

export function failLine(reason: string): string {
  return firstCharacters(`FAIL ${oneLine(reason)}`, REASON_MAX);
}

function joined(separator: string, texts: readonly string[]): string {
  return texts.filter((text) => text !== "").join(separator);
}

/** The JSON objects in a list; anything else in it is skipped. */
export function objectsIn(value: JsonValue | undefined): readonly JsonObject[] {
  return isJsonList(value) ? value.filter(isJsonObject) : [];
}

function textIn(item: JsonObject, name: string): string {
  const value = item.get(name);
  return typeof value === "string" ? value : "";
}
