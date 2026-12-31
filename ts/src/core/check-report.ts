/** What a check of a plugin tells its author: line by line, and how much there is to fix. */

import { writeJson } from "../os/json.ts";
import { countCharacters, firstCharacters, splitLines } from "../os/text.ts";
import { WORDS_MAX } from "./answer.ts";

/** "FAIL" has to be fixed, a "note" is only good to know, and "text" is what the plugin has said. */
export type Mark = "ok" | "note" | "FAIL" | "text";

const MARK_WIDTH = 5;
const NEXT_LINE = "\n      ";
/** A shorter value is no secret. It may be a word that stands everywhere. */
const SECRET_MIN = 4;
const HIDDEN = "[token]";

export class CheckReport {
  readonly #print: (line: string) => void;
  #failures = 0;
  #secrets: readonly string[] = [];

  constructor(print: (line: string) => void) {
    this.#print = print;
  }

  /** How much has to be fixed. */
  get failures(): number {
    return this.#failures;
  }

  /** From now on none of these values is shown. The author may show the report to somebody. */
  hide(values: readonly (string | undefined)[]): void {
    const all = values.filter((value) => value !== undefined);
    // A RESULT: line may have only one line of a value.
    const secrets = new Set([...all, ...all.flatMap(splitLines)].filter((value) => countCharacters(value) >= SECRET_MIN));
    // The longest first: a value may be a part of another one.
    this.#secrets = [...secrets].sort((one, other) => countCharacters(other) - countCharacters(one));
  }

  withoutSecrets(text: string): string {
    return this.#secrets.reduce((left, secret) => without(left, secret), text);
  }

  say(mark: Mark, text: string): void {
    if (mark === "FAIL") this.#failures += 1;
    const lines = splitLines(firstCharacters(this.withoutSecrets(text), WORDS_MAX).toWellFormed());
    this.#print(`${mark.padEnd(MARK_WIDTH)} ${lines.join(NEXT_LINE)}`);
  }
}

/** Also as it looks in JSON, in both ways that programs write it. */
function without(text: string, secret: string): string {
  const inJson = writeJson(secret).slice(1, -1);
  const inAscii = inJson.replace(/[\x7f-\uffff]/g, (char) => `\\u${char.charCodeAt(0).toString(16).padStart(4, "0")}`);
  return [secret, inAscii, inJson].reduce((left, shape) => left.replaceAll(shape, () => HIDDEN), text).toWellFormed();
}
