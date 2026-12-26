/** What the sessions have said and made: the files in logs/, by the names that Python gives them. */

import { lstat, stat } from "node:fs/promises";

import { describeError, unlessGone } from "../os/errors.ts";
import { addLastLine, ensurePrivateFolder, readEnd } from "../os/files.ts";
import { removeFile, removeFolder } from "../os/remove.ts";
import { logText } from "../os/text.ts";

/**
 * Of one log, in bytes. That of a command has no limit, and Python reads all of it. Here nobody
 * else would get an answer meanwhile, and more than its end does not fit into one anyway.
 */
export const LOG_READ_MAX = 32_000_000;

export class Logs {
  readonly #folder: string;
  readonly #most: number;

  constructor(folder: string, most = LOG_READ_MAX) {
    this.#folder = `${folder}/logs`;
    this.#most = most;
  }

  async prepare(): Promise<void> {
    await ensurePrivateFolder(this.#folder);
  }

  /** The path of what the latest turn has said. It is not made shorter: Python does not either. */
  output(sid: string): string {
    return this.#path(`${sid}.md`);
  }

  errors(sid: string): string {
    return this.#path(`${sid}.stderr.log`);
  }

  /** What the latest turn has said so far; "" if there is no log. */
  async read(sid: string): Promise<string> {
    const end = await readEnd(this.output(sid), this.#most);
    if (end === null) return "";
    const text = logText(end.bytes);
    // The first line is not whole, and what is left of it could look like a conclusion.
    return end.cut ? text.slice(text.indexOf("\n") + 1) : text;
  }

  /** Says something below what the latest turn has said. */
  async addLastLine(sid: string, line: string): Promise<void> {
    await addLastLine(this.output(sid), line);
  }

  /** In bytes; 0 if nobody can tell. */
  async size(sid: string): Promise<number> {
    return (await stat(this.output(sid)).catch(() => null))?.size ?? 0;
  }

  /** When something was last written, in seconds since 1970; null if there is no log. */
  async lastWritten(sid: string): Promise<number | null> {
    const found = await Promise.all([this.output(sid), this.errors(sid)].map((path) => lstat(path).catch(() => null)));
    const times = found.filter((file) => file !== null).map((file) => file.mtimeMs / 1000);
    return times.length === 0 ? null : Math.max(...times);
  }

  /**
   * Deletes all logs and files of a session. `turns` is how many logs of earlier turns it may
   * have. Returns what is still there, in words; nothing if all of it is gone.
   */
  async remove(sid: string, turns: number): Promise<string[]> {
    const earlier = Array.from({ length: turns }, (_, index) => this.output(`${sid}.${index + 1}`));
    const problems: string[] = [];
    for (const path of [...earlier, this.output(sid), this.errors(sid)]) {
      await removeFile(path).catch((error: unknown) => problems.push(`cannot remove old log: ${describeError(error)}`));
    }
    // images: what gemini:web has downloaded.
    for (const path of [this.#path(`files/${sid}`), this.#path(`images/${sid}`)]) {
      await unlessGone(removeFolder(path)).catch((error: unknown) =>
        problems.push(`cannot remove old files: ${describeError(error)}`),
      );
    }
    return problems;
  }

  #path(name: string): string {
    return name.startsWith("/") ? name : `${this.#folder}/${name}`;
  }
}
