/** What the sessions have said and made: the files in logs/, by the names that Python gives them. */

import { closeSync } from "node:fs";
import { lstat, mkdir, rename, stat } from "node:fs/promises";
import { join } from "node:path";

import { describeError, unlessGone } from "../os/errors.ts";
import { addLastLine, ensurePrivateFolder, openPrivate, readEnd, readStart } from "../os/files.ts";
import { realPath } from "../os/paths.ts";
import { removeFile, removeFolder } from "../os/remove.ts";
import { countCharacters, logText, strip } from "../os/text.ts";

/**
 * Of one log, in bytes. That of a command has no limit, and Python reads all of it. Here nobody
 * else would get an answer meanwhile, and more than its end does not fit into one anyway.
 */
export const LOG_READ_MAX = 32_000_000;
/** Of one that is longer than that, this much of its start is looked at too. */
const START_MAX = 1_000_000;
const OWNER_ONLY = 0o700;

/** Of most logs both are all of it. */
export interface Said {
  readonly start: string;
  readonly end: string;
}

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

  /** The folder in which a session with a plugin has the files that it hands back. */
  files(sid: string): string {
    return this.#path(`files/${sid}`);
  }

  async prepareFiles(sid: string): Promise<void> {
    await mkdir(this.files(sid), { recursive: true, mode: OWNER_ONLY });
  }

  /** For a session that has not begun: nobody has its sid, so no clean-up would find it. Returns why it is still there, or null. */
  async removeFiles(sid: string): Promise<string | null> {
    try {
      // Also if the user keeps the files of all sessions elsewhere.
      await unlessGone(removeFolder(join(await realPath(this.#path("files")), sid)));
      return null;
    } catch (error) {
      return `cannot remove old files: ${describeError(error)}`;
    }
  }

  /** What the latest turn has said so far; "" if there is no log. */
  async read(sid: string): Promise<string> {
    return (await this.#end(this.output(sid))).text;
  }

  /** The same with its start, however long it is: there an agent says the id of its conversation. */
  async readBoth(sid: string, what: "output" | "errors" = "output"): Promise<Said> {
    const path = what === "output" ? this.output(sid) : this.errors(sid);
    const { text, cut } = await this.#end(path);
    if (!cut) return { start: text, end: text };
    return { start: logText((await readStart(path, START_MAX))?.bytes ?? Buffer.alloc(0)), end: text };
  }

  /** The first `size` bytes of an output, or their end if they are too many: what came later belongs to nobody. */
  async readFirst(name: string, size: number): Promise<{ readonly text: string; readonly cut: boolean }> {
    const found = await readEnd(this.output(name), this.#most, size);
    return found === null ? { text: "", cut: false } : { text: logText(found.bytes), cut: found.cut };
  }

  async #end(path: string): Promise<{ readonly text: string; readonly cut: boolean }> {
    const end = await readEnd(path, this.#most);
    if (end === null) return { text: "", cut: false };
    const text = logText(end.bytes);
    if (!end.cut) return { text, cut: false };
    // The first line is not whole, and what is left of it could look like a conclusion.
    const whole = text.includes("\n") ? text.slice(text.indexOf("\n") + 1) : "";
    if (strip(whole) !== "") return { text: whole, cut: true };
    // It is the last one, too. Then its start is the conclusion, as far as there is room for it.
    const line = await readStart(path, this.#most, "last line");
    return { text: logText(line?.bytes ?? Buffer.alloc(0)), cut: true };
  }

  /**
   * Makes room for the logs of the next turn. They are not emptied: a program that a command has
   * left behind may still write to the old ones.
   */
  async clear(sid: string): Promise<void> {
    await removeFile(this.output(sid));
    await removeFile(this.errors(sid));
  }

  /** Fails if the output of the latest turn cannot be written to: then it could not be emptied for the next one. */
  async checkOutput(sid: string): Promise<void> {
    if (await this.has(sid)) closeSync(openPrivate(this.output(sid), "append"));
  }

  /** Sets the output of the turn with this number aside. False if there is none, or it is there already. */
  async keep(sid: string, turn: number): Promise<boolean> {
    const kept = `${sid}.${turn}`;
    if (!(await this.has(sid)) || (await this.has(kept))) return false;
    await rename(this.output(sid), this.output(kept));
    return true;
  }

  /** Undoes that, because the next turn cannot begin. */
  async putBack(sid: string, turn: number): Promise<void> {
    await rename(this.output(`${sid}.${turn}`), this.output(sid));
  }

  /** Says something below what the latest turn has said. */
  async addLastLine(sid: string, line: string): Promise<void> {
    await addLastLine(this.output(sid), line);
  }

  async has(sid: string): Promise<boolean> {
    return (await unlessGone(lstat(this.output(sid)))) !== undefined;
  }

  /** In bytes; 0 if nobody can tell. */
  async size(sid: string): Promise<number> {
    return (await stat(this.output(sid)).catch(() => null))?.size ?? 0;
  }

  /** Unicode code points in the log file (for history/stats; same rule as Python len on decoded text). */
  async characterCount(sid: string): Promise<number> {
    try {
      const piece = await readStart(this.output(sid), LOG_READ_MAX);
      return countCharacters(logText(piece?.bytes ?? Buffer.alloc(0)));
    } catch {
      return 0;
    }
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
    for (const path of [this.files(sid), this.#path(`images/${sid}`)]) {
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
