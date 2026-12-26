/**
 * The files in handoffs/: one conversation in each, for whoever goes on with it.
 *
 * They may hold what agents have read, also keys, so only their owner can open them, and they go
 * with their session. Nothing in them ever changes. The name of a file is made of all that its
 * content depends on, so if it is there and nobody else has written in it, it is the right one.
 */

import { lstat, readdir, utimes } from "node:fs/promises";

import { sha256, sha256Of } from "../os/digest.ts";
import { describeError, errorCode, unlessGone } from "../os/errors.ts";
import { ensurePrivateFolder, makePrivate, replaceFile } from "../os/files.ts";
import { JsonError, isJsonObject, parseJson, writeJson } from "../os/json.ts";
import type { JsonObject, JsonValue } from "../os/json.ts";
import { LinesFile, ShrunkError } from "../os/lines.ts";
import { removeFile } from "../os/remove.ts";
import { isLocalSid } from "../os/text.ts";

const NAME = /^ho_(?:([0-9a-z-]+)_)?[0-9a-f]{32}\.raw\.json(\.tmp)?$/;
/** What a line with a turn begins with. */
const INDENT = "    ";
/** Of all that is no turn, in bytes. */
const AROUND_MAX = 1_000_000;
/** So many files of one conversation stay if it changes. Each is as large as the conversation. */
const KEPT = 3;
/** The name of a file cannot be longer than 255 bytes. */
const SID_MAX = 100;
/** Hex digits for a conversation, and as many for its state. */
const HALF = 16;

/** How much of a conversation is there: all of it, some, or what paihuo has of the latest turn. */
export type Coverage = "full" | "partial" | "latest-turn";

export interface Source {
  readonly target: string;
  readonly kind: string;
  readonly sid: string | null;
  /** The id of the conversation in the program that keeps it. */
  readonly native_id: string | null;
  readonly url: string | null;
  readonly node: string | null;
  /** The file that was read. */
  readonly path: string;
}

export interface Head {
  readonly id: string;
  readonly source: Source;
  readonly coverage: Coverage;
  /** Why it is not all; null if it is. */
  readonly reason: string | null;
  readonly extracted_at: string;
}

/** What an answer tells of a file. */
export type Written = Readonly<{
  id: string;
  target: string;
  coverage: string;
  reason: string | null;
  path: string;
  /** The SHA-256 of the turns, as JSON without spaces. */
  fingerprint: string;
  bytes: number;
  turn_count: number;
}>;

type Parts = readonly (string | null)[];

/**
 * The same for the same `conversation` in the same `state`. All of one conversation begin alike, and
 * have its session in them, so that the clean-up finds them.
 */
export function handoffId(sid: string | null, conversation: Parts, state: Parts): string {
  const session = sid !== null && isLocalSid(sid) && sid.length <= SID_MAX ? `${sid}_` : "";
  const [which, when] = [conversation, state].map((parts) => sha256([JSON.stringify(parts)]).slice(0, HALF));
  return `ho_${session}${which}${when}`;
}

/** What a file has, next to what an answer tells of it. */
type Found = Written & { readonly files: JsonValue };

export class Handoffs {
  readonly #folder: string;

  constructor(folder: string) {
    this.#folder = `${folder}/handoffs`;
  }

  /**
   * Closes the folder to others, if it is there: it comes with the first file. And deletes what a
   * crash has left half written.
   */
  async prepare(): Promise<void> {
    if ((await unlessGone(lstat(this.#folder))) !== undefined) await ensurePrivateFolder(this.#folder);
    const halves = (await this.#names()).filter((name) => name.endsWith(".tmp"));
    await Promise.all(halves.map((name) => removeFile(this.#path(name))));
  }

  /**
   * The file with this id, or null: also if somebody has changed or damaged it. `now`, in
   * milliseconds since 1970, makes it as good as new.
   */
  async find(id: string, now: number | null = null): Promise<Written | null> {
    const found = await this.#read(id);
    return found === null ? null : this.#again(found, now);
  }

  /** A file that is given once more. Null if a clean-up has just taken it. */
  async #again({ files: _, ...written }: Found, now: number | null): Promise<Written | null> {
    if (now === null) return written;
    const isThere = await unlessGone(utimes(written.path, now / 1000, now / 1000).then(() => true));
    return isThere === true ? written : null;
  }

  /**
   * Writes a conversation down. If there is a file from an earlier state of it that says the same,
   * that one counts. `turns` are JSON without spaces, one text for each.
   */
  async keep(
    head: Head,
    turns: readonly string[],
    files: readonly string[],
    now: number | null = null,
  ): Promise<Written> {
    const fingerprint = sha256(["[", ...turns.map((turn, index) => (index === 0 ? turn : `,${turn}`)), "]"]);
    for (const id of await this.#idsLike(head.id)) {
      const known = await this.#read(id);
      if (known?.fingerprint !== fingerprint || writeJson(known.files) !== writeJson(files)) continue;
      if (known.coverage !== head.coverage || known.reason !== head.reason) continue;
      const again = await this.#again(known, now);
      if (again !== null) return again;
    }
    return this.#write(head, turns, files, fingerprint);
  }

  async #write(head: Head, turns: readonly string[], files: readonly string[], fingerprint: string): Promise<Written> {
    const { id, source, coverage, reason } = head;
    const fields = Object.entries({ ...head, source: { ...source }, fingerprint, turn_count: turns.length });
    const lines = fields.map(([name, value]) => `  ${writeJson(name)}: ${writeJson(value)}`);
    const list = turns.length === 0 ? "" : `\n${INDENT}${turns.join(`,\n${INDENT}`)}\n  `;
    const text = `{\n${lines.join(",\n")},\n  "turns": [${list}],\n  "files": ${writeJson(files)}\n}\n`;
    const path = this.#path(`${id}.raw.json`);
    await ensurePrivateFolder(this.#folder);
    await replaceFile(path, text);
    if (coverage !== "latest-turn") await this.#removeOld(id);
    const bytes = Buffer.byteLength(text);
    return { id, target: source.target, coverage, reason, path, fingerprint, bytes, turn_count: turns.length };
  }

  /** The program still has what is in them. Of a log it is gone: the next turn writes over it. */
  async #removeOld(id: string): Promise<void> {
    const others = (await this.#idsLike(id)).filter((other) => other !== id).slice(KEPT - 1);
    // Whoever still reads one of them can go on. What cannot be removed now is there the next time.
    await Promise.allSettled(others.map((other) => removeFile(this.#path(`${other}.raw.json`))));
  }

  /** The ids of all files of the same conversation, the one first that was asked for last. */
  async #idsLike(id: string): Promise<string[]> {
    const names = (await this.#names()).filter((name) => name.startsWith(id.slice(0, -HALF)) && name.endsWith(".json"));
    const known = await Promise.all(names.map(async (name) => ({ name, used: await this.#lastUsed(name) })));
    return known.toSorted((a, b) => b.used - a.used).map(({ name }) => name.split(".")[0] ?? "");
  }

  /** What a file says of itself, if all of it is as it was written. */
  async #read(id: string): Promise<Found | null> {
    const path = this.#path(`${id}.raw.json`);
    const file = await opened(path);
    if (file === null) return null;
    try {
      await unlessGone(makePrivate(path)); // It may have come back from a backup, with other rights.
      const all = await contentOf(file);
      if (all === null || all.get("id") !== id) return null;
      const [source, coverage, reason] = [all.get("source"), all.get("coverage"), all.get("reason") ?? null];
      const target = isJsonObject(source) ? source.get("target") : null;
      const [fingerprint, count] = [all.get("fingerprint"), all.get("turn_count")];
      if (typeof target !== "string" || typeof coverage !== "string" || typeof fingerprint !== "string") return null;
      if (typeof count !== "number" || (reason !== null && typeof reason !== "string")) return null;
      const files = all.get("files") ?? null;
      return { id, target, coverage, reason, path, fingerprint, bytes: file.size, turn_count: count, files };
    } catch (error) {
      if (error instanceof ShrunkError) return null; // Somebody writes in it right now.
      throw error;
    } finally {
      await file.close();
    }
  }

  /**
   * Deletes the files of sessions that are `gone`, and those that belong to no session and are from
   * before `oldest`, in seconds since 1970. Returns what is still there, in words.
   */
  async cleanUp(oldest: number, gone: ReadonlySet<string>, isThere: (sid: string) => boolean): Promise<string[]> {
    const problems: string[] = [];
    for (const name of await this.#names()) {
      const sid = NAME.exec(name)?.[1];
      try {
        const isDue = sid !== undefined && gone.has(sid);
        const isKept = !isDue && ((sid !== undefined && isThere(sid)) || (await this.#lastUsed(name)) >= oldest);
        if (!isKept) await removeFile(this.#path(name));
      } catch (error) {
        problems.push(`cannot remove an old conversation: ${describeError(error)}`);
      }
    }
    return problems;
  }

  async #lastUsed(name: string): Promise<number> {
    const found = await unlessGone(lstat(this.#path(name)));
    return (found?.mtimeMs ?? 0) / 1000;
  }

  /** Only of files that paihuo has made. */
  async #names(): Promise<string[]> {
    return ((await unlessGone(readdir(this.#folder))) ?? []).filter((name) => NAME.test(name));
  }

  #path(name: string): string {
    return `${this.#folder}/${name}`;
  }
}

/** Null if there is no file, or a link in its place. */
async function opened(path: string): Promise<LinesFile | null> {
  try {
    return await LinesFile.open(path);
  } catch (error) {
    if (["ELOOP", "ENOENT"].includes(errorCode(error))) return null;
    throw error;
  }
}

/** All of a file but its turns. Null if they do not have the fingerprint that it gives. */
async function contentOf(file: LinesFile): Promise<JsonObject | null> {
  const around: string[] = [];
  let [size, count] = [0, 0];
  async function* turns(): AsyncGenerator<Uint8Array> {
    yield Buffer.from("[");
    for await (const { bytes } of file.lines(0, file.size, file.size)) {
      if (bytes === null || size > AROUND_MAX) return;
      if (bytes.toString("latin1", 0, INDENT.length) === INDENT) {
        count += 1;
        yield bytes.subarray(INDENT.length); // With the comma behind it.
      } else {
        size += bytes.length;
        around.push(bytes.toString());
      }
    }
    yield Buffer.from("]");
  }
  const fingerprint = await sha256Of(turns());
  const all = size > AROUND_MAX ? null : parsed(around.join("\n"));
  return all?.get("fingerprint") === fingerprint && all.get("turn_count") === count ? all : null;
}

/** Null if it is no object. */
function parsed(text: string): JsonObject | null {
  try {
    const found = parseJson(text);
    return isJsonObject(found) ? found : null;
  } catch (error) {
    if (error instanceof JsonError) return null;
    throw error;
  }
}
