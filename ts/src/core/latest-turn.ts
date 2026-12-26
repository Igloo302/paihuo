/** What paihuo itself has of a conversation: the log of the latest turn, and how the message began. */

import { countCharacters, lastCharacters } from "../os/text.ts";
import type { Entry } from "./frozen.ts";
import type { Gaps } from "./gaps.ts";
import { textIn } from "./json-lines.ts";
import { LOG_READ_MAX } from "./logs.ts";
import type { Logs } from "./logs.ts";
import { kindOf } from "./session.ts";
import { shownText } from "./show.ts";
import type { SpokenTurns } from "./spoken-turns.ts";

/** So much of a message is kept in the entry of a session. */
const PREVIEW_MAX = 80;
/** Characters of an output. In JSON each may take six bytes, and more than a file can have helps nobody. */
const OUTPUT_MAX = 8_000_000;
/** Sessions of the bridges. A turn of all others writes the begin of its output over that of the message. */
const KEEP_THE_MESSAGE: readonly string[] = ["doubao", "gemini", "grokbot"];
const CUT_OFF = /\n\[truncated at 2MB\]\n?$/;

export async function readLatestTurn(
  sid: string,
  entry: Entry,
  logs: Logs,
  isRunning: boolean,
  turns: SpokenTurns,
  gaps: Gaps,
): Promise<void> {
  const [log, size] = [await logs.read(sid), await logs.size(sid)];
  const isKept = isRunning || KEEP_THE_MESSAGE.includes(kindOf(entry) ?? "");
  const asked = isKept ? (textIn(entry, "preview") ?? "") : "";
  const output = await shownText(entry, log, isRunning);
  const answered = lastCharacters(output, OUTPUT_MAX);
  if (asked !== "") turns.say("user", asked);
  if (answered !== "") turns.say("assistant", answered);
  const isCut = countCharacters(asked) >= PREVIEW_MAX;
  if (!isKept) gaps.note("what the user has said is not kept once the turn is over");
  if (isCut) gaps.note(`of what the user has said there are only the first ${PREVIEW_MAX} characters`);
  if (answered === "") gaps.note("it has no output");
  const isWhole = size <= LOG_READ_MAX && answered === output && !CUT_OFF.test(log.slice(-100));
  if (!isWhole) gaps.note("its log is not whole");
  if (isRunning) gaps.note("the turn still runs");
}
