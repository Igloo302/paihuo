/** A page of what a session has said, as JSON that never fills the context of the one who asks. */

import { isJsonList, isJsonObject, writeJson } from "../os/json.ts";
import type { JsonValue, Writable } from "../os/json.ts";
import { countCharacters, firstCharacters, lastCharacters } from "../os/text.ts";

/** Characters of `stdout`. */
export const ANSWER_MAX = 6000;

/** `markdown` and `items` count, and all else in it stays. Any of them may be of another type if it is from another program. */
export type Page = ReadonlyMap<string, Writable>;

/**
 * The JSON of it with at most 6000 characters, keeping the newest items. To cut the JSON itself
 * would leave the caller with something that cannot be parsed.
 */
export function fitted(page: Page): string {
  const whole = ifItFits(page);
  if (whole !== null) return whole;
  const [items, markdown] = [itemsIn(page), markdownIn(page)];
  const bare = markdown === "" ? page : withThe(page, { markdown: "", markdown_truncated: true });
  // Nobody has asked for items, so the end of the text may take the place.
  const ends = halves(markdown !== "" && items.length === 0);
  const ended = firstThatFits(ends, (size) => withThe(bare, { markdown: lastCharacters(markdown, size) }));
  if (ended !== null) return ended;
  const text = ifItFits(bare);
  if (text !== null) return text;
  const cut = withThe(bare, { items: [], truncated: true });
  const kept = newest(items, ANSWER_MAX - countCharacters(writeJson(cut)));
  const last = kept.length === 0 ? items.at(-1) : undefined;
  const short = firstThatFits(halves(last !== undefined), (size) => withThe(cut, { items: [shortened(last ?? null, size)] }));
  return short ?? ifItFits(withThe(cut, { items: kept })) ?? writeJson({ sid: page.get("sid") ?? null, items: [], truncated: true });
}

function itemsIn(page: Page): readonly JsonValue[] {
  const items = page.get("items") as JsonValue | undefined;
  return isJsonList(items) ? items : [];
}

function markdownIn(page: Page): string {
  const markdown = page.get("markdown");
  return typeof markdown === "string" ? markdown : "";
}

function withThe(page: Page, fields: Readonly<Record<string, Writable>>): Page {
  return new Map([...page, ...Object.entries(fields)]);
}

/** The texts in an item, cut off. */
function shortened(item: JsonValue, size: number): JsonValue {
  if (!isJsonObject(item)) return item;
  return new Map([...item].map(([name, value]) => [name, typeof value === "string" ? firstCharacters(value, size) : value]));
}

/** 6000, 3000, 1500 ... 1. */
function halves(isWanted: boolean): number[] {
  const count = isWanted ? Math.floor(Math.log2(ANSWER_MAX)) + 1 : 0;
  return Array.from({ length: count }, (_, index) => Math.floor(ANSWER_MAX / 2 ** index));
}

function firstThatFits(sizes: readonly number[], page: (size: number) => Page): string | null {
  for (const size of sizes) {
    const text = ifItFits(page(size));
    if (text !== null) return text;
  }
  return null;
}

function ifItFits(page: Page): string | null {
  // A character has one or two units. To write down millions only to count them would take long.
  if (markdownIn(page).length > 2 * ANSWER_MAX || itemsIn(page).length > ANSWER_MAX) return null;
  const text = writeJson(page);
  return countCharacters(text) <= ANSWER_MAX ? text : null;
}

/** As many of the last items as have a place in so many characters. */
function newest(items: readonly JsonValue[], room: number): readonly JsonValue[] {
  let left = room;
  let from = items.length;
  for (; from > 0; from -= 1) {
    left -= countCharacters(writeJson(items[from - 1] ?? null)) + 2; // ", "
    if (left < 0) break;
  }
  return items.slice(from);
}
