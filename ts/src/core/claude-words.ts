/** What Claude Code keeps in the name of the user, and what of it the user has really said. */

import { strip } from "../os/text.ts";

/**
 * "output" is that of a command that the user has started himself. `isAfterReminder` tells that a
 * note of the program stood before the words.
 */
export type Said =
  | { readonly kind: "words"; readonly text: string; readonly isAfterReminder?: true }
  | { readonly kind: "output"; readonly text: string }
  | { readonly kind: "interrupted" | "nothing" | "unknown" };

const INTERRUPTED = ["[Request interrupted by user]", "[Request interrupted by user for tool use]"];
const SUMMARY = "This session is being continued from a previous conversation that ran out of context";
const [REMINDER, REMINDER_END] = ["<system-reminder>", "</system-reminder>"];
/** The program puts something that it has to say between these. */
const NOTES = `ide_diagnostics ide_opened_file ide_selection local-command-caveat local-command-stderr
  local-command-stdout task-notification user-prompt-submit-hook`.split(/\s+/);
const BETWEEN_NOTES = new RegExp(`^\\s*<(?:${NOTES.join("|")})\\b[^]*</(?:${NOTES.join("|")})>\\s*$`);
/** And between these what the user has typed, if it was no message. */
const TYPED = `bash-input bash-stderr bash-stdout command-args command-message command-name
  skill-format`.split(/\s+/);
const TAG = new RegExp(`\\s*<(${[...NOTES, ...TYPED].join("|")})\\b[^>]*>`, "y");

/** Whether a text is what the program has made of the conversation so far. */
export function isSummary(text: string): boolean {
  return text.startsWith(SUMMARY);
}

/** A text is from the program only if there is nothing else in it: people paste such things, too. */
export function saidIn(whole: string): Said {
  const text = withoutReminders(whole);
  if (text === null) return { kind: "unknown" };
  if (strip(text) === "") return { kind: "nothing" };
  if (INTERRUPTED.includes(strip(text))) return { kind: "interrupted" };
  const tags = tagsIn(text);
  // Between two notes there may be words, or the first one has such a tag in its own text.
  if (tags === null && BETWEEN_NOTES.test(text)) return { kind: "unknown" };
  const said = tags === null ? null : typedIn(tags);
  if (said !== null) return said;
  return text === whole ? { kind: "words", text } : { kind: "words", text, isAfterReminder: true };
}

/** What stands in each tag, if a text is made of tags that are known, and has each of them once. */
function tagsIn(text: string): ReadonlyMap<string, string> | null {
  const found = new Map<string, string>();
  const end = text.trimEnd().length;
  for (let at = 0; at < end; ) {
    TAG.lastIndex = at;
    const name = TAG.exec(text)?.[1];
    if (name === undefined || (TYPED.includes(name) && found.has(name))) return null;
    const close = text.indexOf(`</${name}>`, TAG.lastIndex);
    if (close < 0) return null;
    found.set(name, text.slice(TAG.lastIndex, close));
    at = close + name.length + 3;
  }
  return found;
}

/** As it was typed: `/review the last one` or `! ls`. Null if somebody else has written the tags. */
function typedIn(tags: ReadonlyMap<string, string>): Said | null {
  if (!TYPED.some((name) => tags.has(name))) return { kind: "nothing" };
  const [command, input] = [tags.get("command-name"), tags.get("bash-input")];
  const outputs = [tags.get("bash-stdout"), tags.get("bash-stderr")].filter((one) => one !== undefined);
  // The program writes only one of the three.
  if ([command, input, outputs[0]].filter((one) => one !== undefined).length !== 1) return null;
  if (command !== undefined) return { kind: "words", text: strip(`${command} ${tags.get("command-args") ?? ""}`) };
  if (input !== undefined) return { kind: "words", text: `! ${input}` };
  return { kind: "output", text: outputs.filter(Boolean).join("\n") };
}

/**
 * Without what the program has put before the words, such as the user's settings. In the middle of
 * a text it is something that the user has written. Null if one of them has no end.
 */
function withoutReminders(text: string): string | null {
  let rest = text;
  for (;;) {
    const start = rest.search(/\S/);
    if (start < 0 || !rest.startsWith(REMINDER, start)) return rest === text ? text : rest.slice(Math.max(0, start));
    const end = rest.indexOf(REMINDER_END, start);
    if (end < 0) return null;
    rest = rest.slice(end + REMINDER_END.length);
  }
}
