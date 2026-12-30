/** What stands where a switch or a text should be may be anything. This is what paihuo.py makes of it. */

import { asNumber, isTruthy, pythonStr } from "./json.ts";
import type { JsonValue } from "./json.ts";
import { strip } from "./text.ts";

/** Whether somebody says yes to a switch. Everything else is a no. */
export function isYes(value: JsonValue | undefined): boolean {
  if (typeof value === "string") return ["1", "true", "yes"].includes(strip(value).toLowerCase());
  return value === true || asNumber(value) === 1;
}

/** What `str(value or "")` is in Python. */
export function textOf(value: JsonValue | undefined): string {
  return isTruthy(value) ? pythonStr(value ?? null) : "";
}
