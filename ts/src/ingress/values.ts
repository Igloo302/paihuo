/**
 * The forms that a value may have: a field of a query is always a text, and in the arguments of a
 * tool it may be anything. Both ways in take the same ones and refuse the others in the same words.
 */

import { asNumber } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { isDigits, strip } from "../os/text.ts";

/** Why nobody can do what was asked for. The message is for the one who has asked. */
export class WrongValue extends Error {
  override readonly name = "WrongValue";
}

/** Null if it is not there. One that is too large counts as `most`. */
export function wholeNumber(value: JsonValue | undefined, name: string, least: number, most = Infinity): number | null {
  if (value === undefined || value === null || value === "") return null;
  let number: number | null = null;
  if (typeof value === "number" || typeof value === "bigint") number = Number(value);
  else if (typeof value === "string" && isDigits(strip(value))) number = Number(strip(value));
  if (number === null) throw new WrongValue(`${name} must be an integer`);
  if (number < least) throw new WrongValue(`${name} must be >= ${least}`);
  return Math.min(number, most);
}

/** A text that is not empty, or null if it is not there. */
export function textOrNull(value: JsonValue | undefined, name: string): string | null {
  const text = value ?? null;
  if (text !== null && (typeof text !== "string" || text === "")) throw new WrongValue(`${name} must be a string`);
  return text;
}

/** A switch that has to be on or off. */
export function flagIn(value: JsonValue | undefined, name: string): boolean {
  const word = typeof value === "string" ? strip(value).toLowerCase() : value;
  if (word === true || word === 1 || word === "1" || word === "true" || word === "yes") return true;
  if (word === false || word === 0 || word === "0" || word === "false" || word === "no") return false;
  throw new WrongValue(`${name} must be a boolean`);
}

/** Whether somebody says yes to a switch. Everything else is a no. */
export function isYes(value: JsonValue | undefined): boolean {
  if (typeof value === "string") return ["1", "true", "yes"].includes(strip(value).toLowerCase());
  return value === true || asNumber(value) === 1;
}
