/**
 * The files that a thread of Codex is in. If the user edits an earlier message, a new file begins,
 * and names the place in the old one from which it goes on.
 */

import type { JsonObject } from "../os/json.ts";
import { LinesFile } from "../os/lines.ts";
import { Gaps } from "./gaps.ts";
import { objectIn, objectsIn, textIn } from "./json-lines.ts";

const UUID = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/;

/** One file of a thread. */
export interface Rollout {
  readonly path: string;
  /** Its own id: that of the thread, or another one if the user has edited the thread. */
  readonly id: string;
}

export interface Piece {
  readonly path: string;
  /** In bytes; null for all of it. */
  readonly end: number | null;
}

/** The files that a thread is in, in the order in which it was written. */
export async function piecesOf(rollouts: readonly Rollout[], gaps: Gaps): Promise<readonly Piece[]> {
  let [left, now] = [rollouts.slice(1), rollouts[0]];
  if (now === undefined) return [];
  let pieces: readonly Piece[] = [{ path: now.path, end: null }];
  for (;;) {
    const base = await baseOf(now.path);
    if (base === null) return pieces;
    const [id, end] = [textIn(base, "thread_id") ?? "", base.get("end_byte_offset")];
    const before: Rollout | undefined = left.find((one) => one.id === id);
    const size = before === undefined ? 0 : await withFile(before.path, async (file) => file.size);
    if (before === undefined || typeof end !== "number" || end > size) {
      const from = UUID.test(id) ? `the conversation ${id}` : "another conversation";
      gaps.note(`it goes on from ${from}, and what was said there is not in it`);
      return pieces;
    }
    pieces = [{ path: before.path, end }, ...pieces];
    left = left.filter((one) => one !== before); // So a circle has an end.
    now = before;
  }
}

/** Where a file goes on from, as its first line tells. */
async function baseOf(path: string): Promise<JsonObject | null> {
  return withFile(path, async (file) => {
    for await (const { fields } of objectsIn(file, new Gaps(), 0)) {
      if (fields !== null) return objectIn(objectIn(fields, "payload"), "history_base");
    }
    return null;
  });
}

export async function withFile<T>(path: string, work: (file: LinesFile) => Promise<T>): Promise<T> {
  const file = await LinesFile.open(path);
  try {
    return await work(file);
  } finally {
    await file.close();
  }
}
