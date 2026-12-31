/** From a line of paihuo.mjs back to src/: for the trace that a user has sent. */

import { SourceMap } from "node:module";
import type { SourceMapPayload } from "node:module";

/** As an address, or as a plain path. An address has no spaces, but there may be brackets in it. */
const PLACE = /(?:file:\/\/\S*?|[^\s(]*)\bpaihuo\.mjs:(\d+):(\d+)/g;

/** The text with src/... for each place in paihuo.mjs. `map` has to be that of the same version. */
export function translated(text: string, map: string): string {
  const lines = new SourceMap(JSON.parse(map) as SourceMapPayload);
  const { length } = (JSON.parse(map) as SourceMapPayload).mappings.split(";");
  return text.replace(PLACE, (place: string, line: string, column: string) => {
    if (Number(line) > length) return place; // Of another version. The map would name its own last line.
    // A trace counts from 1, a map from 0.
    const found = lines.findEntry(Number(line) - 1, Number(column) - 1);
    return "originalSource" in found ? `${found.originalSource}:${found.originalLine + 1}:${found.originalColumn + 1}` : place;
  });
}
