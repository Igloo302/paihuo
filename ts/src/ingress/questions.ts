/** What a request wants to know from the Core, whether it comes as a query or as the arguments of a tool. */

import { WAIT_MAX_SEC } from "../core/core.ts";
import type { IslandQuestion, SendQuestion, ShowQuestion, WaitQuestion } from "../core/core.ts";
import { isJsonList } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { isYes } from "../os/loose.ts";
import { strip } from "../os/text.ts";
import { queryFields } from "../os/url.ts";
import { WrongValue, flagIn, textOrNull, wholeNumber } from "./values.ts";

/** Seconds. Many MCP clients give up on a tool after 60. */
export const WAIT_SEC = 120;
export const TOOL_WAIT_SEC = 45;
const TOO_MANY = "provide sid, sids, or run, not multiple";

/** A field by its name; undefined if it is not there. Those of a query have no spaces around them. */
export type Fields = (name: string) => JsonValue | undefined;

/** The sid as it was written: the Core knows which spaces do not count. */
export function sidIn(fields: Fields): string {
  const sid = fields("sid");
  if (typeof sid !== "string" || strip(sid) === "") throw new WrongValue("sid required");
  return sid;
}

/** The text of a task or a message. */
export function wordsIn(fields: Fields): string {
  const text = fields("text");
  if (typeof text !== "string" || text === "") throw new WrongValue("text required");
  return text;
}

/** A message. All but its sid and its text stays as it came: a node has to get it so. */
export function sendQuestion(fields: Fields): SendQuestion {
  const [sid, text] = [sidIn(fields), wordsIn(fields)];
  for (const name of ["model", "effort"]) textOrNull(fields(name), name);
  return { sid, text, more: givenIn(fields, ["steer", "model", "effort"]) };
}

/** Those of the fields that are there, with their values as they came. */
export function givenIn(fields: Fields, names: readonly string[]): JsonObject {
  const given = names.map((name) => [name, fields(name)] as const);
  return new Map(given.filter((field): field is [string, JsonValue] => field[1] !== undefined));
}

export function showQuestion(fields: Fields): ShowQuestion {
  const sid = sidIn(fields);
  const [limit, offset] = [wholeNumber(fields("limit"), "limit", 0), wholeNumber(fields("offset"), "offset", 0) ?? 0];
  const extract = fields("extract") ?? "";
  if (typeof extract !== "string") throw new WrongValue("extract must be result");
  return { sid, limit, offset, extract: strip(extract) };
}

/** For the routes and tools that only Vibe Island has. Null if there is no such one. */
export function islandQuestion(what: string, fields: Fields): IslandQuestion | null {
  switch (what) {
    case "usage":
      return { what };
    case "tasks":
      return { what, pending: isYes(fields("pending")) };
    case "earlier":
      return { what, limit: wholeNumber(fields("limit"), "limit", 1) };
    case "inbox": {
      const limit = fields("limit");
      // paihuo has no maximum of its own here, so the number goes on as it was written.
      return { what, limit: wholeNumber(limit, "limit", 0) === null ? null : strip(String(limit)) };
    }
    case "find": {
      const q = fields("q");
      if (typeof q !== "string" || strip(q) === "") throw new WrongValue("q required");
      return { what, q, timeout: wholeNumber(fields("timeout"), "timeout", 1) };
    }
    default:
      return null;
  }
}

/** Its values, and not only the first: `sid` may be there more than once, and an empty one is a mistake. */
export function waitInQuery(query: string): WaitQuestion {
  const all = queryFields(query, true);
  const first = (name: string): string => strip(all.get(name)?.find((value) => value !== "") ?? "");
  const [sid = "", ...others] = (all.get("sid") ?? []).map(strip);
  const run = first("run");
  let sids: readonly string[] | null = null;
  if (all.has("sids")) {
    if (all.has("sid") || run !== "") throw new WrongValue(TOO_MANY);
    sids = (all.get("sids") ?? []).flatMap((value) => value.split(",")).map(strip);
    if (sids.includes("")) throw new WrongValue("sids must be a non-empty comma-separated list");
  } else if (others.length > 0) {
    if (run !== "") throw new WrongValue(TOO_MANY);
    sids = [sid, ...others];
    if (sids.includes("")) throw new WrongValue("sids must not contain empty values");
  }
  const who = { sid: sids === null ? sid : "", sids, run };
  return waitFor(who, all.get("summary")?.at(-1), all.get("attention")?.at(-1), first("timeout"), WAIT_SEC);
}

export function waitInArguments(args: JsonObject): WaitQuestion {
  const text = (name: string): string => {
    const value = args.get(name) ?? "";
    if (typeof value !== "string") throw new WrongValue(`${name} must be a string`);
    return strip(value);
  };
  const [sid, run, given] = [text("sid"), text("run"), args.get("sids") ?? null];
  if (given !== null && (!isJsonList(given) || given.length === 0)) throw new WrongValue("sids must be a non-empty list");
  const sids = (given ?? []).map((item) => {
    if (typeof item !== "string" || strip(item) === "") throw new WrongValue("sids must contain non-empty strings");
    return strip(item);
  });
  const who = { sid, sids: given === null ? null : sids, run };
  return waitFor(who, args.get("summary") ?? undefined, args.get("attention") ?? undefined, args.get("timeout"), TOOL_WAIT_SEC);
}

/** "" and null stand for what nobody has named, and `usual` for the time if none is given. */
function waitFor(
  { sid, sids, run }: { readonly sid: string; readonly sids: readonly string[] | null; readonly run: string },
  summary: JsonValue | undefined,
  attention: JsonValue | undefined,
  time: JsonValue | undefined,
  usual: number,
): WaitQuestion {
  const count = [sid !== "", sids !== null, run !== ""].filter(Boolean).length;
  if (count === 0) throw new WrongValue("sid or run required");
  if (count > 1) throw new WrongValue(TOO_MANY);
  const wanted = summary === undefined ? null : flagIn(summary, "summary");
  const onAttention = attention === undefined ? undefined : flagIn(attention, "attention");
  const timeout = wholeNumber(time, "timeout", 1, WAIT_MAX_SEC) ?? usual;
  const named = onAttention === undefined ? {} : { attention: onAttention };
  if (sids !== null) return { sids, timeout, summary: wanted ?? true, ...named };
  return sid === "" ? { run, timeout, summary: wanted, ...named } : { sid, timeout, ...named };
}
