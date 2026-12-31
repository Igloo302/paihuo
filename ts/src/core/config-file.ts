/** A file that the user writes, such as acp-targets.json. It is read at every use, so a change needs no restart. */

import { lstat } from "node:fs/promises";
import { basename } from "node:path";

import { errorCode, systemWords } from "../os/errors.ts";
import { NotAFileError, readStart } from "../os/files.ts";
import { JsonError, parsePythonJson } from "../os/json.ts";
import type { JsonValue } from "../os/json.ts";
import { strictText } from "../os/text.ts";

const MEGABYTES_MAX = 50;

/** What is in it, or in words what is wrong with it. */
export type Config =
  | { readonly data: JsonValue; readonly problem: null }
  | { readonly data: null; readonly problem: string };

export async function readConfig(path: string): Promise<Config> {
  const wrong = (words: string): Config => ({ data: null, problem: `${basename(path)} ${words}` });
  try {
    const start = await readStart(path, MEGABYTES_MAX * 1_000_000);
    if (start === null) return wrong("cannot be read: No such file or directory");
    if (start.cut) return wrong(`is larger than ${MEGABYTES_MAX} MB`);
    const text = strictText(start.bytes);
    return text === null ? wrong("is not valid JSON: it is not UTF-8") : { data: parsePythonJson(text), problem: null };
  } catch (error) {
    if (error instanceof NotAFileError) return { data: null, problem: error.message };
    if (error instanceof JsonError) return wrong(`is not valid JSON: ${error.message}`);
    if (errorCode(error) === "") throw error; // It is a mistake of ours.
    return wrong(`cannot be read: ${systemWords(error)}`);
  }
}

/** Whether there is anything with this name, be it a link into nowhere. */
export function isThere(path: string): Promise<boolean> {
  return lstat(path).then(() => true, () => false);
}
