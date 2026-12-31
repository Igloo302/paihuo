/**
 * The JSON of what a session has said, with so few characters that it never fills the context of
 * the one who asks. To cut the JSON itself would leave him with something that cannot be parsed.
 */

import { Float, writeJson } from "../os/json.ts";
import type { Writable } from "../os/json.ts";
import { countCharacters, firstCharacters, lastCharacters } from "../os/text.ts";

/** Characters of `stdout`. */
export const ANSWER_MAX = 6000;

/** Often it has `sid`, `markdown` and `items`. What else there is belongs to who has written it. */
type Shown = ReadonlyMap<string, Writable>;

/** At most 6000 characters, with the newest items that have a place. */
export function fitted(data: Shown): string {
  const whole = ifItFits(data);
  if (whole !== null) return whole;
  const [items, markdown] = [itemsIn(data), data.get("markdown")];
  const text = typeof markdown === "string" ? markdown : "";
  const bare = text === "" ? data : changed(data, { markdown: "", markdown_truncated: true });
  const short = ifItFits(bare);
  // If nobody has asked for items, the end of the text may take the place.
  const ends = halves(text !== "" && items.length === 0);
  if (short !== null) return firstThatFits(ends, (size) => changed(bare, { markdown: lastCharacters(text, size) })) ?? short;
  const cut = changed(bare, { items: [], truncated: true });
  const none = { sid: data.get("sid") ?? null, items: [], truncated: true };
  const empty = ifItFits(cut);
  if (empty === null) return writeJson(none);
  const kept = newest(items, ANSWER_MAX - countCharacters(empty));
  const last = kept.length === 0 ? items.at(-1) : undefined;
  const shortened = firstThatFits(halves(last !== undefined), (size) => changed(cut, { items: [shorter(last ?? null, size)] }));
  return shortened ?? ifItFits(changed(cut, { items: kept })) ?? writeJson(none);
}

function itemsIn(data: Shown): readonly Writable[] {
  const items = data.get("items");
  return Array.isArray(items) ? items : [];
}

function changed(data: Shown, fields: { readonly [name: string]: Writable }): Shown {
  return new Map([...data, ...Object.entries(fields)]);
}

/** 6000, 3000, 1500 ... 1. */
function halves(isWanted: boolean): number[] {
  const count = isWanted ? Math.floor(Math.log2(ANSWER_MAX)) + 1 : 0;
  return Array.from({ length: count }, (_, index) => Math.floor(ANSWER_MAX / 2 ** index));
}

function firstThatFits(sizes: readonly number[], data: (size: number) => Shown): string | null {
  for (const size of sizes) {
    const text = ifItFits(data(size));
    if (text !== null) return text;
  }
  return null;
}

function ifItFits(data: Writable, most = ANSWER_MAX): string | null {
  if (leastOf(data, most) > most) return null;
  const text = writeJson(data);
  return countCharacters(text) <= most ? text : null;
}

/**
 * The JSON of it has at least so many characters. This counts no further than `most`: to write down
 * millions of them only to count them would take long, and nobody else gets an answer meanwhile.
 */
function leastOf(value: Writable | undefined, most: number): number {
  if (value === undefined) return 0; // It is left out.
  if (typeof value === "string") return 1 + value.length / 2; // A character has one or two units.
  if (value === null || typeof value !== "object" || value instanceof Float) return 1;
  let count = 2;
  for (const inside of value instanceof Map || Array.isArray(value) ? value.values() : Object.values(value)) {
    count += leastOf(inside, most - count);
    if (count > most) break;
  }
  return count;
}

/** As many of the last items as have a place in so many characters. */
function newest(items: readonly Writable[], room: number): readonly Writable[] {
  let left = room;
  let from = items.length;
  for (; from > 0; from -= 1) {
    const text = ifItFits(items[from - 1] ?? null, left - 2); // ", "
    if (text === null) break;
    left -= countCharacters(text) + 2;
  }
  return items.slice(from);
}

/** An item with only the first characters of each of its texts. Of one that is no object nothing can be left out. */
function shorter(item: Writable, size: number): Writable {
  if (item === null || typeof item !== "object" || Array.isArray(item)) return item;
  const fields = item instanceof Map ? [...item] : Object.entries(item);
  return new Map(fields.map(([name, value]) => [name, typeof value === "string" ? firstCharacters(value, size) : value]));
}
