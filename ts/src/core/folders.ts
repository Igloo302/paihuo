/**
 * In which folders a task may run.
 *
 * An agent reads what is in its folder, and may write there. So the folder with the key and the
 * logs is none, however somebody spells it, nor one above it. Files are compared and not their
 * names: a link leads anywhere, and a Mac takes capital letters for small ones.
 */

import type { BigIntStats } from "node:fs";
import { lstat, mkdir, stat } from "node:fs/promises";
import { dirname, isAbsolute, join, resolve } from "node:path";

import type { JsonValue } from "../os/json.ts";
import { expandUser, realPath } from "../os/paths.ts";
import { countCharacters, strip } from "../os/text.ts";
import { refusal } from "./answer.ts";
import type { Answer } from "./answer.ts";

const LENGTH_MAX = 4096;
/**
 * Below the first one a Mac has every file by its number, and nobody can tell what is above that
 * file. After each of the other two may come any path, also one of those.
 */
const BY_NUMBER = /^\/\.(?:vol|nofollow|resolve)\//;
/** Here a Mac has the folders of its users once more. */
const DATA_VOLUME = "/System/Volumes/Data";
const OWNER_ONLY = 0o700;
const MISSING = "folder must be an existing directory";
const RELATIVE = "folder must be an absolute path or begin with ~";
const NOT_LISTED = "folder is not allowed: to allow it, list it in PAIHUO_FOLDERS and restart paihuo (see README)";
const OURS =
  "folder is not allowed: paihuo starts nothing in its own folder, except in workspace/, " +
  "in a bridge profile (gemini:web or doubao:desktop), or in a folder above one of them";
/** A browser keeps logins there. */
const PROFILES = ["GEMINI_CHROME_PROFILE", "DOUBAO_PROFILE"];

export interface FolderParts {
  /** The folder of paihuo itself. */
  readonly base: string;
  /** The folder of the user. */
  readonly home: string;
  /** The only folders that are allowed, as real paths. Null for `home` without its private parts. */
  readonly roots: readonly string[] | null;
  readonly environment: Readonly<Record<string, string | undefined>>;
}

export type Place =
  | { readonly folder: string; readonly refusal: null }
  | { readonly folder: null; readonly refusal: Answer };

export class Folders {
  readonly #parts: FolderParts;
  readonly #workspace: string;

  constructor(parts: FolderParts) {
    this.#parts = parts;
    this.#workspace = join(parts.base, "workspace");
  }

  /** Where a new task runs; in the workspace if it names no folder. */
  async forTask(named: string | null): Promise<Place> {
    try {
      await mkdir(this.#workspace, { recursive: true, mode: OWNER_ONLY });
    } catch (error) {
      if (named === null) throw error;
    }
    // Not our own folder: the key and the logs would be in the project of the agent.
    if (named === null) return { folder: await realPath(this.#workspace), refusal: null };
    const raw = strip(named);
    const path = expandUser(raw, this.#parts.home);
    const isNone = /^[~/].*\0/s.test(raw); // The system knows no name with a zero byte.
    if (isNone || countCharacters(path) > LENGTH_MAX) return refused(400, MISSING);
    if (!path.startsWith("/")) return refused(400, RELATIVE);
    return this.#checked(await realPath(path));
  }

  /** The same for the next turn of a session: its folder may not be allowed any more. */
  async forNextTurn(folder: JsonValue | undefined): Promise<Place> {
    // A task without a folder may run in the workspace whatever is set by now.
    const isOurs = (folder ?? null) === null || folder === (await realPath(this.#workspace));
    if (isOurs) return this.forTask(null);
    return typeof folder === "string" ? this.forTask(folder) : refused(400, MISSING);
  }

  /** Whether it is there comes last: nobody learns that about a folder that is not allowed. */
  async #checked(path: string): Promise<Place> {
    if (!(await this.#isListed(path))) return refused(403, NOT_LISTED);
    if (await this.#isOurs(path)) return refused(403, OURS);
    // A link that nobody may read is still there, and the system follows it.
    if (!(await isFolder(path)) || (await hasLink(path))) return refused(400, MISSING);
    return { folder: path, refusal: null };
  }

  async #isListed(path: string): Promise<boolean> {
    const { home, roots } = this.#parts;
    // Tasks without a folder run there anyway, and in ~/.paihuo it is hidden.
    if ((await namesBelow(this.#workspace, path)) !== null) return true;
    if (roots !== null) {
      for (const root of roots) if ((await namesBelow(root, path)) !== null) return true;
      return false;
    }
    const [first] = (await namesBelow(home, path)) ?? [];
    // Hidden folders and Library have passwords and mail, and the folder of the user has all of them.
    if (first === undefined || first.startsWith(".")) return false;
    return !(await isSameFile(join(home, first), join(home, "Library")));
  }

  /** Whether it shows what is ours: in our folder but for the workspace, or anywhere above it. */
  async #isOurs(path: string): Promise<boolean> {
    if (BY_NUMBER.test(path)) return true; // It may be.
    const { base, environment } = this.#parts;
    for (const name of PROFILES) {
      const raw = environment[name];
      if (!raw) continue;
      const profile = name === "DOUBAO_PROFILE" && !isAbsolute(raw) ? join(base, raw) : raw;
      if ((await namesBelow(profile, path)) !== null || (await isAbove(path, resolve(profile)))) return true;
    }
    if (await isAbove(path, base)) return true;
    const [first] = (await namesBelow(base, path)) ?? [];
    return first !== undefined && !(await isSameFile(join(base, first), this.#workspace));
  }
}

function refused(status: number, error: string): Place {
  return { folder: null, refusal: refusal(status, error) };
}

/**
 * Whether a path is a folder or above it, or above the link by which the folder is named. On a Mac
 * also by way of its data volume.
 */
async function isAbove(path: string, folder: string): Promise<boolean> {
  const real = await realPath(folder);
  for (const way of [real, folder, DATA_VOLUME + real]) if ((await namesBelow(path, way)) !== null) return true;
  return false;
}

/** The names that lead from a folder to a path in it; none if both are the same, null if it is elsewhere. */
export async function namesBelow(folder: string, path: string): Promise<readonly string[] | null> {
  const wanted = await statOf(folder);
  const names: string[] = [];
  for (let at = path; !areSame(wanted, await statOf(at)); at = dirname(at)) {
    if (at === "/") return null;
    names.unshift(at.slice(at.lastIndexOf("/") + 1));
  }
  return names;
}

export async function isSameFile(path: string, other: string): Promise<boolean> {
  return areSame(await statOf(path), await statOf(other));
}

/** What is not there is not the same as anything, not even as itself. */
function areSame(one: BigIntStats | null, other: BigIntStats | null): boolean {
  return one !== null && other !== null && one.dev === other.dev && one.ino === other.ino;
}

/** Null if it is not there, or not for us to see. */
function statOf(path: string): Promise<BigIntStats | null> {
  return stat(path, { bigint: true }).catch(() => null);
}

async function isFolder(path: string): Promise<boolean> {
  return (await statOf(path))?.isDirectory() ?? false;
}

/** Whether a part of a path is a link. realPath() leaves one only if nobody may read it. */
export async function hasLink(path: string): Promise<boolean> {
  for (let at = path; at !== "/"; at = dirname(at)) {
    if ((await lstat(at).catch(() => null))?.isSymbolicLink()) return true;
  }
  return false;
}
