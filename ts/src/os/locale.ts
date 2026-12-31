/** Which locales a system has. In one that it does not have, a program knows only ASCII, as in "C". */

import { spawnSync } from "node:child_process";
import { existsSync } from "node:fs";

/** A Mac has a folder for each locale, but for these two. */
const FOLDERS = "/usr/share/locale";
/** What Linux calls ASCII. It takes the names in several spellings, so it has to be asked. */
const ASCII = "ANSI_X3.4-1968";
const ANSWER_MS = 5000;

/** Whether this name is "C" here, or as good as that. */
export function isPlainLocale(name: string): boolean {
  if (name === "C") return true;
  // There it is another one than "C", at least for Python.
  if (process.platform === "darwin") return name !== "POSIX" && !existsSync(`${FOLDERS}/${name}`);
  const env = { ...process.env, LC_ALL: name };
  // Without this program we cannot know, and leave it as it is.
  return spawnSync("locale", ["charmap"], { env, encoding: "utf8", timeout: ANSWER_MS }).stdout?.trim() === ASCII;
}
