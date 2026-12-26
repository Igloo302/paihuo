/**
 * What the command of a cli: target is told, and what its words mean.
 *
 * Nothing here starts or reads anything. The commands are those of others: one of them may take a
 * prompt for an option, or say that all is well and fail a moment later.
 */

import { firstCharacters, lastLine, oneLine, resultOf, strip, stripEnd } from "../os/text.ts";
import {
  NO_EXTRACT,
  STOPPED,
  commandConclusion,
  conclusionFrom,
  extractOf,
  firstFieldWords,
  jsonFieldValues,
  newestValue,
} from "./conclusion.ts";
import { withFields } from "./frozen.ts";
import type { Fields } from "./frozen.ts";
import type { Said } from "./logs.ts";
import type { CliTarget } from "./targets.ts";

export const PREVIEW_MAX = 80;
const RESULT_MAX = 300;
const REPORT = "做完最后一行输出 RESULT: <一句话结论>，失败输出 RESULT: FAIL <原因>。";
/** The id becomes an argument of the next command. It must not look like an option or a path. */
const SESSION_ID = /^[0-9A-Za-z][0-9A-Za-z._:-]{0,199}$/;

/** A task that asks the agent for a line with its conclusion. */
export function withReport(text: string): string {
  return `${stripEnd(text)}\n\n${REPORT}`;
}

/** The arguments of a turn. `way` says whether it begins the conversation `session` or goes on with it. */
export function argumentsOf(
  { args, conversation }: CliTarget,
  way: "first" | "later",
  session: string,
  prompt: string,
): readonly string[] {
  // Functions in the place of texts: a "$&" in a text would stand for something else.
  const own = conversation?.[way].map((word) => word.replaceAll("{id}", () => session)) ?? [];
  // First the id, which has no braces. The prompt may have any.
  const all = conversation === null ? args : args.flatMap((word) => (word === "{session}" ? own : [word]));
  // A command would take a prompt that begins with "-" for an option.
  const pad = prompt.startsWith("-") ? " " : "";
  if (!all.some((word) => word.includes("{prompt}"))) return [...all, pad + prompt];
  return all.map((word) => {
    const text = word.replaceAll("{prompt}", () => prompt);
    return word.startsWith("{prompt}") ? pad + text : text;
  });
}

/** The id that an agent has given its conversation: the first one that can be one. */
export async function sessionIdIn(output: string, path: string): Promise<string | null> {
  for await (const id of jsonFieldValues(output, path)) if (SESSION_ID.test(id)) return id;
  return null;
}

export interface CommandEnd {
  /** Why somebody has ended it: "" if that was asked for, and null if nobody has. */
  readonly stopped: string | null;
  /** Whether its time was over. */
  readonly isLate: boolean;
  /** Null if it could not even start; then the reason is in its errors. */
  readonly exit: number | null;
}

/** What the entry of a session has to say about the end of a turn. */
export async function outcomeOf(
  target: CliTarget,
  { stopped, isLate, exit }: CommandEnd,
  output: Said,
  errors: Said,
): Promise<Fields> {
  if (stopped !== null) {
    return stopped === "" ? { activity: "done", result: STOPPED } : { activity: "failed", result: `FAIL ${stopped}` };
  }
  if (isLate) return { activity: "failed", result: `FAIL timeout after ${target.timeout}s` };
  const extract = extractOf(target.extract);
  const found = extract === null ? null : await commandConclusion(output.end, extract);
  const words = target.conversation !== null && extract?.kind === "json-field" ? await wordsIn(output, extract.path) : output.start;
  if (exit !== 0) {
    const path = target.conversation?.errorPath ?? null;
    const reason = (path !== null && strip(await newestValue(output.end, path))) || found || "";
    const preview = firstCharacters(words || errors.start, PREVIEW_MAX);
    return { activity: "failed", result: failureLine(exit, output.end, reason, errors.end), preview };
  }
  const fields = {
    activity: found === null ? "failed" : "done",
    result: found ?? NO_EXTRACT,
    preview: firstCharacters(words, PREVIEW_MAX),
  };
  return { ...fields, result: conclusionFrom(withFields(undefined, { ...fields, kind: "cli" }), output.end) };
}

/** For the preview. Without any, it is what the command has printed. */
async function wordsIn({ start, end }: Said, path: string): Promise<string> {
  const first = await firstFieldWords(start, path, PREVIEW_MAX);
  if (first !== "" || start === end) return first || start;
  return (await firstFieldWords(end, path, PREVIEW_MAX)) || start; // It may have begun with megabytes of something else.
}

/** One line that begins with FAIL, whatever the command has said before it failed. */
function failureLine(exit: number | null, output: string, conclusion: string, errors: string): string {
  const result = resultOf(output) ?? "";
  // It said RESULT: before it failed; what it said last is the reason.
  const said = oneLine((result.startsWith("FAIL") ? result : resultOf(conclusion)) || conclusion);
  if (said.startsWith("FAIL")) return firstCharacters(said, RESULT_MAX);
  const reason = said || oneLine(lastLine(errors));
  const what = exit === null ? "FAIL cannot start" : `FAIL exit ${exit}`;
  return firstCharacters(reason === "" ? what : `${what}: ${reason}`, RESULT_MAX);
}
