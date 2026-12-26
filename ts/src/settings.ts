/** What the environment says about how paihuo runs. A wrong value stops the start, in Python's words. */

import { existsSync, realpathSync, statSync } from "node:fs";
import { delimiter, isAbsolute, join, resolve } from "node:path";

import type { Programs } from "./core/core.ts";
import { StartError } from "./os/errors.ts";
import { isPlainLocale } from "./os/locale.ts";
import { expandUser } from "./os/paths.ts";
import { firstCharacters, isDigits, pythonRepr } from "./os/text.ts";

const PORT = 8977;
const PORT_MAX = 65_535;
const KEEP_DAYS_MAX = 999_999_999;
const SHOWN_MAX = 40; // Characters of a bad number.

export interface Settings {
  readonly port: number;
  /** Days without activity after which a session is removed; 0 keeps all of them. */
  readonly keepDays: number;
  /** The only folders in which a task may run. Null for the folder of the user without its private parts. */
  readonly folders: readonly string[] | null;
  /** Where Claude Code and Codex keep their files. They ask the same variables. */
  readonly programs: Programs;
}

type Environment = Readonly<Record<string, string | undefined>>;

/** An old Mac has only the second one. */
const [LOCALE, OLD_LOCALE] = ["C.UTF-8", "UTF-8"];

/** `home` is the folder of the user, for a "~" in a path. */
export function readSettings(env: Environment, home: string): Settings {
  const keepDays = keepDaysIn(env["PAIHUO_KEEP_DAYS"] || "0");
  const port = portIn(env["PAIHUO_PORT"] ?? String(PORT));
  const programs = {
    claude: resolve(env["CLAUDE_CONFIG_DIR"] || join(home, ".claude")),
    codex: resolve(env["CODEX_HOME"] || join(home, ".codex")),
  };
  return { port, keepDays, folders: foldersIn(env["PAIHUO_FOLDERS"] ?? "", home), programs };
}

/**
 * The variables for the agents. A service has no locale, and without one that the system knows some
 * programs write "?" for what is not ASCII. Python sets one then, so the agents of paihuo.py have
 * always had it.
 */
export function agentEnvironment(env: Environment): Environment {
  if (env["LC_ALL"] || !isPlainLocale(env["LC_CTYPE"] || env["LANG"] || "C")) return env;
  const isOld = process.platform === "darwin" && !existsSync(`/usr/share/locale/${LOCALE}`);
  return { ...env, LC_CTYPE: isOld ? OLD_LOCALE : LOCALE };
}

function keepDaysIn(raw: string): number {
  if (isDigits(raw) && Number(raw) <= KEEP_DAYS_MAX) return Number(raw);
  const shown = firstCharacters(pythonRepr(raw), SHOWN_MAX);
  throw new StartError(`PAIHUO_KEEP_DAYS must be a whole number of days from 0 to ${KEEP_DAYS_MAX}, not ${shown}`);
}

function portIn(raw: string): number {
  if (isDigits(raw) && Number(raw) >= 1 && Number(raw) <= PORT_MAX) return Number(raw);
  throw new StartError(`PAIHUO_PORT must be a number from 1 to ${PORT_MAX}, not ${pythonRepr(raw)}`);
}

function foldersIn(raw: string, home: string): readonly string[] | null {
  if (raw === "") return null;
  return raw.split(delimiter).map((item) => {
    const path = expandUser(item, home);
    // The real path: a link may lead elsewhere tomorrow, and with it the tasks.
    if (isAbsolute(path) && isFolder(path)) return realpathSync(path);
    const rule = "must list existing folders, each absolute or beginning with ~";
    throw new StartError(`PAIHUO_FOLDERS ${rule}, not ${pythonRepr(item)}`);
  });
}

function isFolder(path: string): boolean {
  try {
    return statSync(path).isDirectory();
  } catch {
    return false; // It is not there, or not for us.
  }
}
