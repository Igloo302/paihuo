/** What a text can be recognised by. */

import { createHash } from "node:crypto";

/** The SHA-256 of pieces of text, one after the other, as if they were one: 64 hex digits. */
export function sha256(pieces: Iterable<string>): string {
  const hash = createHash("sha256");
  for (const piece of pieces) hash.update(piece);
  return hash.digest("hex");
}

/** The same for pieces that come one by one, as from a large file. */
export async function sha256Of(pieces: AsyncIterable<Uint8Array>): Promise<string> {
  const hash = createHash("sha256");
  for await (const piece of pieces) hash.update(piece);
  return hash.digest("hex");
}
