/**
 * The command line of a check: `--check-plugin <folder> [--target <name>] [--prompt <text>]`.
 *
 * `paihuo check-plugin` passes on what its user has written, and tells a mistake there by the words
 * of paihuo.py. So this reads them as argparse does, and has the same words.
 */

import type { CheckQuestion } from "./core/plugin-check.ts";

const USAGE = "usage: paihuo.py [-h] --check-plugin FOLDER [--target TARGET]\n                 [--prompt PROMPT]\n";
const HELP = `${USAGE}
Without arguments, paihuo starts its server.

options:
  -h, --help            show this help message and exit
  --check-plugin FOLDER
                        check a plugin instead
  --target TARGET       the target to try; without it, the first one
  --prompt PROMPT       also do one turn with this text
`;
const CHECK = "--check-plugin";
const OPTIONS: readonly string[] = [CHECK, "--target", "--prompt"];
const HELP_OPTIONS: readonly string[] = ["-h", "--help"];
const NEGATIVE_NUMBER = /^-(?:\d+|\d*\.\d+)$/;

export type Line =
  | { readonly asked: CheckQuestion }
  /** Somebody only wants to know how this works. */
  | { readonly shown: string }
  | { readonly refusal: string };

/** Whether a command line is one of these. All others start a server. */
export function isCheck(words: readonly string[]): boolean {
  return words.some((word) => word === CHECK || word.startsWith(`${CHECK}=`));
}

export function readLine(words: readonly string[]): Line {
  const found = new Map<string, string>();
  const unknown: string[] = [];
  for (let at = 0; at < words.length; at += 1) {
    const word = words[at] ?? "";
    if (word === "--") { // After it nothing is an option any more, and here there is nothing else.
      unknown.push(...words.slice(at));
      break;
    }
    const equals = word.indexOf("=");
    const [name, value] = equals < 0 ? [word, null] : [word.slice(0, equals), word.slice(equals + 1)];
    if (HELP_OPTIONS.includes(name)) {
      return value === null ? { shown: HELP } : refused(`argument -h/--help: ignored explicit argument '${value}'`);
    }
    if (!OPTIONS.includes(name)) {
      unknown.push(word);
      continue;
    }
    const next = words[at + 1];
    if (value === null && (next === undefined || looksLikeOption(next))) return refused(`argument ${name}: expected one argument`);
    if (value === null) at += 1;
    found.set(name, value ?? next ?? "");
  }
  const folder = found.get(CHECK);
  if (folder === undefined) return refused(`the following arguments are required: ${CHECK}`);
  if (unknown.length > 0) return refused(`unrecognized arguments: ${unknown.join(" ")}`);
  return { asked: { folder, target: found.get("--target") ?? null, prompt: found.get("--prompt") ?? null } };
}

/** Then it is no value for the option before it. A text with a space is one, unless it begins like an option of ours. */
function looksLikeOption(word: string): boolean {
  if (!word.startsWith("-") || word === "-" || NEGATIVE_NUMBER.test(word)) return false;
  const [name = ""] = word.split("=", 1);
  return !word.includes(" ") || (word.includes("=") && [...OPTIONS, ...HELP_OPTIONS].includes(name));
}

function refused(words: string): Line {
  return { refusal: USAGE + words };
}
