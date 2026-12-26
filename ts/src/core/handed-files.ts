/**
 * The files that a plugin hands back in a turn: which of them count, and their list.
 *
 * It says where a file is, and whoever reads the answer opens that. So it has to be in the folder
 * that paihuo has made for this session, wherever links lead. What the plugin does to the file
 * later, nobody checks.
 */

import { lstat, stat } from "node:fs/promises";
import { join } from "node:path";

import { writeJson } from "../os/json.ts";
import type { JsonObject } from "../os/json.ts";
import { realPath } from "../os/paths.ts";
import { countCharacters } from "../os/text.ts";
import { pathOfFile } from "../os/url.ts";
import { hasLink, namesBelow } from "./folders.ts";

/** In one turn. */
export const FILES_MAX = 20;
/** Characters of the list as JSON: an answer has not much more for everything. */
const CHARS_MAX = 5000;
/** What would break a line of a log, or cannot be written to registry.json. Names of real files, such as screenshots, have other odd characters. */
const BAD_IN_PATH = /[\0-\x1f\x7f-\x9f\u2028\u2029\p{Cs}]/u;

/** The path of a file that a `resource_link` names, or null if it is not in this folder. */
export async function handedFile(link: JsonObject, folder: string): Promise<string | null> {
  const uri = link.get("uri");
  const named = typeof uri === "string" ? pathOfFile(uri) : null;
  // One that long is never listed, and to look for it may take minutes.
  if (named === null || !named.startsWith("/") || BAD_IN_PATH.test(named) || countCharacters(named) > CHARS_MAX) return null;
  const [path, root] = [await realPath(named), await realPath(folder)];
  if ((await hasLink(path)) || (await isLink(folder)) || !(await isFile(path))) return null;
  const names = await namesBelow(root, path);
  if (names === null || names.length === 0) return null;
  // A Mac has more than one way to the same folder, so not as it was given.
  const found = join(root, ...names);
  return BAD_IN_PATH.test(found) ? null : found;
}

export class HandedFiles {
  readonly #folder: string;
  readonly #refused: () => void;
  #paths: readonly string[] = [];
  #isOver = false;

  /** `refused` is called for each file that does not get on the list. */
  constructor(folder: string, refused: () => void) {
    this.#folder = folder;
    this.#refused = refused;
  }

  get paths(): readonly string[] {
    return this.#paths;
  }

  /** The turn is over, and its list stays as it is. */
  end(): void {
    this.#isOver = true;
  }

  /** Puts a file on the list. False if it does not get there. */
  async take(link: JsonObject): Promise<boolean> {
    const path = await handedFile(link, this.#folder);
    if (path !== null && !this.#isOver && !this.#paths.includes(path)) {
      const paths = [...this.#paths, path];
      if (paths.length <= FILES_MAX && countCharacters(writeJson(paths)) <= CHARS_MAX) this.#paths = paths;
    }
    const isListed = path !== null && this.#paths.includes(path);
    if (!isListed) this.#refused();
    return isListed;
  }
}

async function isLink(path: string): Promise<boolean> {
  return (await lstat(path).catch(() => null))?.isSymbolicLink() === true;
}

async function isFile(path: string): Promise<boolean> {
  return (await stat(path).catch(() => null))?.isFile() === true;
}
