/**
 * What is in the Store cannot be changed by those who read it.
 *
 * An entry of registry.json is a Map, and Object.freeze() does not keep a Map from changing. So the
 * Store has its own kind, all the way down: a mistake elsewhere is an error where it is made, and
 * not a session that is different in memory and on the disk.
 */

import { Float, isJsonList } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";

/** A session as registry.json has it, with the fields that this version does not know. */
export type Entry = JsonObject;
export type Fields = Readonly<Record<string, JsonValue>>;

class FrozenObject extends Map<string, JsonValue> {
  /** The values have to be frozen already. */
  constructor(fields: Iterable<readonly [string, JsonValue]>) {
    super();
    for (const [name, value] of fields) super.set(name, value);
    Object.freeze(this);
  }

  override set(): never {
    throw new TypeError("only the Store changes a session");
  }

  override delete(): never {
    return this.set();
  }

  override clear(): never {
    return this.set();
  }
}

/**
 * The same value, but nobody can change it. RangeError if it is in no JSON.
 *
 * Its texts are copies. A short one that was cut out of a log is only a look at a part of it, and
 * would keep all of it in memory for as long as there is the session.
 */
export function frozen(value: JsonValue): JsonValue {
  if (typeof value === "string") return JSON.parse(JSON.stringify(value)) as string; // This keeps half a character, too.
  if (value instanceof FrozenObject) return value;
  if (value instanceof Map) return new FrozenObject([...value].map(([name, item]) => [name, frozen(item)]));
  if (isJsonList(value)) return Object.freeze(value.map(frozen));
  const number = value instanceof Float ? value.value : value;
  // Else no session could be saved any more, and nobody would know why.
  if (typeof number === "number" && !Number.isFinite(number)) throw new RangeError(`${number} is not in JSON`);
  return value instanceof Float ? Object.freeze(new Float(value.value)) : value;
}

/** An entry with new values. They come in the place of the old ones, or at the end. */
export function withFields(before: Entry | undefined, fields: Fields): Entry {
  const added = Object.entries(fields).map(([name, value]) => [name, frozen(value)] as const);
  return new FrozenObject([...(before ?? []), ...added]);
}

/** An entry without some of its fields. */
export function withoutFields(before: Entry, names: readonly string[]): Entry {
  return new FrozenObject([...before].filter(([name]) => !names.includes(name)));
}
